import os
import re
import sys
import time
import asyncio
import numpy as np
from pyrogram import Client, filters
from pyrogram.raw import functions as raw_functions, types as raw_types
from pytgcalls import PyTgCalls, filters as call_filters, idle
from pytgcalls.types import Device, Direction, ExternalMedia, MediaStream, RecordStream, StreamFrames
from pytgcalls.types.raw import AudioParameters

os.environ["PYTHONUNBUFFERED"] = "1"
try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass


def log(msg: str):
    print(msg, flush=True)


API_ID = int(os.getenv("API_ID", "11924767"))
API_HASH = os.getenv("API_HASH", "51a1971b068c8a7c87b86270ce7a9d48")
SESSION_STRING = os.getenv(
    "SESSION_STRING",
    "BQC19R8AoW7k8Z7UPxTjsA7SRknDfH-skLYFdiILWXuuu38iUQ2f7tx4fnx5geSbDwxlut_qwZuzZP9oNaJ_oaNliFt6viC2QSuYFV_0EfCc-IHlqTAxXxXpxQ_keF3wYYdnODn4wQLWJXykw5WOP5e07NHh3lzODudm9oOzkH-Hn2nre8tFpaUQKnqNfcw6j0EH5J8nwJ3jzCqD726VMHZYsWG76Mk3SO8rmk1jkIdVyfkBo4xyp8UWBC04BI4Tmb33KiV1vd__uPvitMS3-mVJVY_kp1e0nFQobrelU9Ami7yvgh6UWxtxW0NmT1rtpKy3jNrpmOsAgNKbBMmSnWQAcGSDmAAAAAIoIANgAA",
).strip()

OWNER_ID = int(os.getenv("OWNER_ID", "8250164886"))
MAIN_CHAT_ID = int(os.getenv("MAIN_CHAT_ID", "-1003779447181"))

if not SESSION_STRING:
    raise RuntimeError("SESSION_STRING missing in environment variables!")

AUDIO_PARAMETERS = AudioParameters(
    bitrate=48000,
    channels=2,
)

app = None
call_py = None
sudo_users = set()
VOLUME_MULTIPLIER = 200
attacker_chat_ids = []
muted_chat_ids = set()
force_muted = set()
active_calls_cache = {}
active_calls_cooldown = {}
last_mute_state = {}


def _extract_flood_seconds(exc: Exception) -> int:
    try:
        text = str(exc)
        if "Please wait" in text and "seconds" in text:
            parts = text.split("Please wait")[1]
            num = "".join(ch for ch in parts if ch.isdigit() or ch.isspace())
            num = num.strip().split()[0]
            return int(num)
        m = re.search(r"FLOOD_WAIT_?(\d+)", text)
        if m:
            return int(m.group(1))
    except Exception:
        pass
    return 10


async def _get_group_call(chat_id: int):
    if app is None:
        return None
    if chat_id in active_calls_cache:
        return active_calls_cache[chat_id]

    now = time.time()
    cooldown_until = active_calls_cooldown.get(chat_id)
    if cooldown_until and now < cooldown_until:
        return None

    try:
        peer = await app.resolve_peer(chat_id)
        full_chat = None

        if isinstance(peer, raw_types.InputPeerChannel) or hasattr(peer, "channel_id"):
            try:
                res = await app.invoke(raw_functions.channels.GetFullChannel(channel=peer))
                full_chat = getattr(res, "full_chat", None)
            except Exception as e:
                secs = _extract_flood_seconds(e)
                active_calls_cooldown[chat_id] = time.time() + max(1, secs)
                log(f"⚠️ GetFullChannel failed for {chat_id}: {e}")
                return None

        if full_chat is None:
            try:
                target_chat_id = getattr(peer, "chat_id", chat_id)
                res = await app.invoke(raw_functions.messages.GetFullChat(chat_id=target_chat_id))
                full_chat = getattr(res, "full_chat", None)
            except Exception as e:
                secs = _extract_flood_seconds(e)
                active_calls_cooldown[chat_id] = time.time() + max(1, secs)
                log(f"⚠️ GetFullChat failed for {chat_id}: {e}")
                return None

        if full_chat and getattr(full_chat, "call", None):
            call_obj = full_chat.call
            active_calls_cache[chat_id] = call_obj
            return call_obj
    except Exception as e:
        active_calls_cooldown[chat_id] = time.time() + 5
        log(f"⚠️ _get_group_call failed for {chat_id}: {e}")

    return None


async def _set_participant_mute_ui(chat_id: int, muted: bool):
    if app is None:
        return
    try:
        call_obj = await _get_group_call(chat_id)
        if not call_obj:
            return
        await app.invoke(
            raw_functions.phone.EditGroupCallParticipant(
                call=call_obj,
                participant=raw_types.InputPeerSelf(),
                muted=muted,
            )
        )
    except Exception as e:
        secs = _extract_flood_seconds(e)
        active_calls_cooldown[chat_id] = time.time() + max(1, secs)
        if chat_id in active_calls_cache:
            active_calls_cache.pop(chat_id, None)
        log(f"⚠️ _set_participant_mute_ui failed for {chat_id}: {e}")


def get_sender_id(message):
    if message.from_user:
        return message.from_user.id
    if getattr(message, "outgoing", False):
        return OWNER_ID
    return None


def is_allowed(user_id):
    return user_id is not None and (int(user_id) == OWNER_ID or int(user_id) in sudo_users)


def is_owner(user_id):
    return user_id is not None and int(user_id) == OWNER_ID


def in_main_chat(message):
    return bool(message.chat and message.chat.id == MAIN_CHAT_ID)


def register_handlers(client: Client, calls: PyTgCalls):
    @calls.on_update(call_filters.stream_frame(Direction.INCOMING, Device.MICROPHONE))
    async def audio_data(_: PyTgCalls, update: StreamFrames):
        forward_chat_ids = [x for x in attacker_chat_ids if x != update.chat_id and x not in muted_chat_ids]
        if not forward_chat_ids or not update.frames:
            return

        mixed_output = np.zeros(len(update.frames[0].frame) // 2, dtype=np.int32)

        for frame_data in update.frames:
            source_samples = np.frombuffer(frame_data.frame, dtype=np.int16).astype(np.int32)
            mixed_output[:len(source_samples)] += source_samples

        mixed_output //= max(len(update.frames), 1)

        mixed_f = mixed_output.astype(np.float32)
        max_abs = np.max(np.abs(mixed_f))
        if max_abs > 0:
            normalized = mixed_f / max_abs * 30000.0
        else:
            normalized = mixed_f

        boosted = normalized * float(VOLUME_MULTIPLIER)
        clipped = np.clip(boosted, -32768.0, 32767.0).astype(np.int16)

        for f_chat_id in forward_chat_ids:
            await calls.send_frame(
                f_chat_id,
                Device.MICROPHONE,
                clipped.tobytes(),
            )

    @calls.on_update(call_filters.stream_frame(Direction.INCOMING, Device.MICROPHONE))
    async def sync_mute_state(_: PyTgCalls, update: StreamFrames):
        if update.chat_id != MAIN_CHAT_ID:
            return

        is_sending = any(len(frame.frame) > 0 for frame in update.frames)

        for cid in attacker_chat_ids:
            desired_ui_muted = True if cid in force_muted else not is_sending

            try:
                if is_sending and cid not in force_muted:
                    await calls.unmute(cid)
                else:
                    await calls.mute(cid)
            except Exception as e:
                log(f"⚠️ Stream mute/unmute failed in {cid}: {e}")

            prev = last_mute_state.get(cid)
            if prev is None or prev != desired_ui_muted:
                await _set_participant_mute_ui(cid, muted=desired_ui_muted)
                last_mute_state[cid] = desired_ui_muted

    @calls.on_update(call_filters.call_participant())
    async def participant_update_handler(_, update):
        try:
            chat_id = getattr(update, "chat_id", None)
            if chat_id is None or chat_id not in attacker_chat_ids:
                return

            participant = getattr(update, "participant", None)
            if not participant:
                return

            me = await client.get_me()
            bot_id = me.id
            peer = getattr(participant, "peer", None)
            if not peer:
                return

            user_id = getattr(peer, "user_id", None) or getattr(
                getattr(peer, "peer", None), "user_id", None
            )

            if user_id == bot_id and getattr(participant, "muted", None) is False:
                try:
                    await calls.mute(chat_id)
                except Exception:
                    pass
                await _set_participant_mute_ui(chat_id, muted=True)
                last_mute_state[chat_id] = True
                log(f"⚠️ Admin reopened mic in {chat_id}, forcing mute UI again.")

        except Exception as e:
            log(f"⚠️ participant_update_handler error: {e}")

    @client.on_message(filters.all, group=0)
    async def debug_any_msg(_, message):
        cid = message.chat.id if message.chat else None
        uid = message.from_user.id if message.from_user else None
        txt = message.text or message.caption or f"<{message.media}>"
        log(f"📩 MSG chat={cid} from={uid} out={getattr(message, 'outgoing', False)} text={txt!r}")

    @client.on_message(filters.command("setchat", [".", ".."]), group=1)
    async def setchat_cmd(_, message):
        if not in_main_chat(message) or not is_allowed(get_sender_id(message)):
            return
        log("⚡ CMD setchat")

        if len(message.command) < 2:
            return await message.reply("Usage: `.setchat <chat_id>`")

        try:
            chat_id = int(message.command[1])
            if chat_id in attacker_chat_ids:
                return await message.reply("⚠️ Already in attacker list.")
            attacker_chat_ids.append(chat_id)

            await calls.play(
                chat_id,
                MediaStream(ExternalMedia.AUDIO, AUDIO_PARAMETERS),
            )
            await calls.record(
                chat_id,
                RecordStream(True, AUDIO_PARAMETERS),
            )

            if chat_id in muted_chat_ids or chat_id in force_muted:
                try:
                    await calls.mute(chat_id)
                except Exception as e:
                    log(f"⚠️ Failed to mute new chat {chat_id}: {e}")
                await _set_participant_mute_ui(chat_id, muted=True)
                last_mute_state[chat_id] = True

            await message.reply(f"✅ Chat {chat_id} added.")
        except ValueError:
            await message.reply("❌ Invalid chat ID.")
        except Exception as e:
            log(f"⚠️ setchat failed for {chat_id}: {e}")
            await message.reply(f"❌ Error: {e}")

    @client.on_message(filters.command("delchat", [".", ".."]), group=1)
    async def delchat_cmd(_, message):
        if not in_main_chat(message) or not is_allowed(get_sender_id(message)):
            return
        log("⚡ CMD delchat")

        if len(message.command) < 2:
            return await message.reply("Usage: `.delchat <chat_id>`")

        try:
            chat_id = int(message.command[1])
            if chat_id in attacker_chat_ids:
                attacker_chat_ids.remove(chat_id)
                muted_chat_ids.discard(chat_id)
                active_calls_cache.pop(chat_id, None)
                last_mute_state.pop(chat_id, None)
                await message.reply(f"❌ Chat {chat_id} removed.")
            else:
                await message.reply("⚠️ Chat not in list.")
        except ValueError:
            await message.reply("❌ Invalid chat ID.")

    @client.on_message(filters.command("showchats", [".", ".."]), group=1)
    async def showchats_cmd(_, message):
        if not in_main_chat(message) or not is_allowed(get_sender_id(message)):
            return
        log("⚡ CMD showchats")

        if not attacker_chat_ids:
            return await message.reply("⚠️ No attacker chats set.")
        await message.reply("📋 Attacker Chats:\n" + "\n".join(str(cid) for cid in attacker_chat_ids))

    @client.on_message(filters.command("sudo", [".", ".."]), group=1)
    async def add_sudo_cmd(_, message):
        if not in_main_chat(message) or not is_owner(get_sender_id(message)):
            return
        log("⚡ CMD sudo")

        if len(message.command) < 2:
            return await message.reply("Usage: `.sudo <user_id>`")

        try:
            user_id = int(message.command[1])
            sudo_users.add(user_id)
            await message.reply(f"✅ User {user_id} added as sudo.")
        except ValueError:
            await message.reply("❌ Invalid user ID.")

    @client.on_message(filters.command("sudolist", [".", ".."]), group=1)
    async def sudolist_cmd(_, message):
        if not in_main_chat(message) or not is_owner(get_sender_id(message)):
            return
        log("⚡ CMD sudolist")

        if not sudo_users:
            return await message.reply("No sudo users.")
        await message.reply("🛡️ Sudo Users:\n" + "\n".join(str(uid) for uid in sudo_users))

    @client.on_message(filters.command("deletesudo", [".", ".."]), group=1)
    async def delete_sudo_cmd(_, message):
        if not in_main_chat(message) or not is_owner(get_sender_id(message)):
            return
        log("⚡ CMD deletesudo")

        if len(message.command) < 2:
            return await message.reply("Usage: `.deletesudo <user_id>`")

        try:
            user_id = int(message.command[1])
            if user_id in sudo_users:
                sudo_users.remove(user_id)
                await message.reply(f"❌ User {user_id} removed.")
            else:
                await message.reply("User not in list.")
        except ValueError:
            await message.reply("❌ Invalid user ID.")

    @client.on_message(filters.command("end", [".", ".."]), group=1)
    async def end_cmd(_, message):
        if not in_main_chat(message) or not is_allowed(get_sender_id(message)):
            return
        log("⚡ CMD end")

        await message.reply("🛑 Ending all attacker VCs...")

        for chat_id in attacker_chat_ids:
            if chat_id == MAIN_CHAT_ID:
                continue
            try:
                await calls.leave_call(chat_id)
            except Exception as e:
                log(f"Error leaving {chat_id}: {e}")

        attacker_chat_ids.clear()
        muted_chat_ids.clear()
        force_muted.clear()
        active_calls_cache.clear()
        last_mute_state.clear()
        await message.reply("✅ All attacker VCs ended.")

    @client.on_message(filters.command("vol", [".", ".."]), group=1)
    async def set_volume_cmd(_, message):
        global VOLUME_MULTIPLIER
        if not in_main_chat(message) or not is_allowed(get_sender_id(message)):
            return
        log("⚡ CMD vol")

        if len(message.command) < 2:
            return await message.reply("Usage: `.vol <number>`")

        try:
            vol = float(message.command[1])
            if vol <= 0:
                return await message.reply("⚠️ Volume must be > 0.")
            VOLUME_MULTIPLIER = vol
            await message.reply(f"✅ Volume set to {VOLUME_MULTIPLIER}")
        except ValueError:
            await message.reply("❌ Invalid number.")

    @client.on_message(filters.command("mute", [".", ".."]), group=1)
    async def mute_cmd(_, message):
        if not in_main_chat(message) or not is_allowed(get_sender_id(message)):
            return
        log("⚡ CMD mute")

        targets = attacker_chat_ids if len(message.command) == 1 else [int(x) for x in message.command[1:] if x.lstrip("-").isdigit()]
        for cid in targets:
            if cid in attacker_chat_ids:
                muted_chat_ids.add(cid)
                force_muted.add(cid)
                try:
                    await calls.mute(cid)
                except Exception as e:
                    log(f"⚠️ Failed to mute {cid}: {e}")
                await _set_participant_mute_ui(cid, muted=True)
                last_mute_state[cid] = True
        await message.reply(f"🔇 Muted: {', '.join(str(cid) for cid in targets)}")

    @client.on_message(filters.command("unmute", [".", ".."]), group=1)
    async def unmute_cmd(_, message):
        if not in_main_chat(message) or not is_allowed(get_sender_id(message)):
            return
        log("⚡ CMD unmute")

        targets = attacker_chat_ids if len(message.command) == 1 else [int(x) for x in message.command[1:] if x.lstrip("-").isdigit()]
        for cid in targets:
            muted_chat_ids.discard(cid)
            force_muted.discard(cid)
            try:
                await calls.unmute(cid)
            except Exception as e:
                log(f"⚠️ Failed to unmute {cid}: {e}")
            await _set_participant_mute_ui(cid, muted=False)
            last_mute_state[cid] = False
        await message.reply(f"🔊 Unmuted: {', '.join(str(cid) for cid in targets)}")

    @client.on_message(filters.command("mutelist", [".", ".."]), group=1)
    async def mutelist_cmd(_, message):
        if not in_main_chat(message) or not is_allowed(get_sender_id(message)):
            return
        log("⚡ CMD mutelist")

        if not muted_chat_ids and not force_muted:
            return await message.reply("⚠️ No muted chats.")
        all_muted = muted_chat_ids.union(force_muted)
        await message.reply("🔇 Muted Attacker Chats:\n" + "\n".join(str(x) for x in all_muted))


async def run_bot():
    global app, call_py
    app = Client(
        "py-tgcalls",
        api_id=API_ID,
        api_hash=API_HASH,
        session_string=SESSION_STRING,
        no_updates=False,
    )
    call_py = PyTgCalls(app)
    register_handlers(app, call_py)

    await app.start()
    me = await app.get_me()
    log(f"👤 Logged in as: {me.id} (@{me.username})")
    await call_py.start()

    try:
        await call_py.play(MAIN_CHAT_ID, MediaStream(ExternalMedia.AUDIO, AUDIO_PARAMETERS))
        await call_py.record(MAIN_CHAT_ID, RecordStream(True, AUDIO_PARAMETERS))
        log(f"✅ Bot joined MAIN_CHAT_ID: {MAIN_CHAT_ID}")
    except Exception as e:
        log(f"⚠️ Failed to join MAIN_CHAT_ID: {e}")

    log("✅ Bot started!")
    await idle()
    await app.stop()


def main():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(run_bot())
    finally:
        loop.close()


if __name__ == "__main__":
    main()
