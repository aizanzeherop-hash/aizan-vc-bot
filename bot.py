import asyncio
import os
from pyrogram import Client, filters
from pyrogram.types import Message
from pytgcalls import PyTgCalls
from pytgcalls.types import AudioQuality, MediaStream
import yt_dlp

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
BOT_TOKEN = os.environ["BOT_TOKEN"]
SESSION_STRING = os.environ["SESSION_STRING"]
OWNER_ID = int(os.environ["OWNER_ID"])
LOGGER_GROUP_ID = int(os.environ["LOGGER_GROUP_ID"])

bot = Client(
    "AizanVCBot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    in_memory=True,
)

assistant = Client(
    "AizanVCAssistant",
    api_id=API_ID,
    api_hash=API_HASH,
    session_string=SESSION_STRING,
    in_memory=True,
)

call_py = PyTgCalls(assistant)

YDL_OPTS = {
    "format": "bestaudio/best",
    "noplaylist": True,
    "quiet": True,
    "default_search": "ytsearch",
}

QUEUES: dict[int, list[tuple[str, str]]] = {}


async def get_audio_url(query: str) -> tuple[str, str]:
    loop = asyncio.get_running_loop()

    def _extract():
        with yt_dlp.YoutubeDL(YDL_OPTS) as ydl:
            info = ydl.extract_info(query, download=False)
            if "entries" in info and info["entries"]:
                info = info["entries"][0]
            return info["url"], info.get("title", "Audio")

    return await loop.run_in_executor(None, _extract)


async def play_next(chat_id: int, status_msg: Message | None = None):
    queue = QUEUES.get(chat_id)
    if not queue:
        try:
            await call_py.leave_call(chat_id)
        except Exception:
            pass
        if status_msg:
            await status_msg.edit_text("Queue khatam ho gayi, VC se leave kar liya.")
        return

    stream_url, title = queue[0]
    await call_py.play(
        chat_id,
        MediaStream(
            stream_url,
            audio_parameters=AudioQuality.HIGH,
        ),
    )
    if status_msg:
        await status_msg.edit_text(f"Playing: **{title}**")


@bot.on_message(group=1)
async def any_msg_debug(_, message: Message):
    print(
        f"ANY MSG chat={message.chat.id} type={message.chat.type} text={message.text!r}",
        flush=True,
    )


@bot.on_message(filters.command("start"), group=0)
async def start_cmd(_, message: Message):
    print(f"START HIT chat={message.chat.id}", flush=True)
    try:
        await message.reply_text(
            "Aizan VC Bot online hai.\n"
            "Group VC mein gaana chalane ke liye group mein /play <song name or link> bhejein."
        )
        print("START REPLY SENT", flush=True)
    except Exception as e:
        print(f"START REPLY ERROR: {e}", flush=True)


@bot.on_message(filters.command("play") & filters.group, group=0)
async def play_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: /play <song name or YouTube link>")
        return

    query = " ".join(message.command[1:])
    status_msg = await message.reply_text("Search aur stream taiyar ho raha hai...")
    try:
        stream_url, title = await get_audio_url(query)
        chat_id = message.chat.id
        if chat_id not in QUEUES:
            QUEUES[chat_id] = []
        QUEUES[chat_id].append((stream_url, title))

        if len(QUEUES[chat_id]) == 1:
            await play_next(chat_id, status_msg)
        else:
            await status_msg.edit_text(
                f"Queue mein add ho gaya (#{len(QUEUES[chat_id])}): **{title}**"
            )
    except Exception as e:
        await status_msg.edit_text(f"Error: {e}")


@bot.on_message(filters.command("skip") & filters.group, group=0)
async def skip_cmd(_, message: Message):
    chat_id = message.chat.id
    if chat_id not in QUEUES or not QUEUES[chat_id]:
        await message.reply_text("Abhi koi gaana queue mein nahi hai.")
        return

    QUEUES[chat_id].pop(0)
    status_msg = await message.reply_text("Skipping...")
    try:
        await play_next(chat_id, status_msg)
    except Exception as e:
        await status_msg.edit_text(f"Skip error: {e}")


@bot.on_message(filters.command(["stop", "end"]) & filters.group, group=0)
async def stop_cmd(_, message: Message):
    chat_id = message.chat.id
    QUEUES[chat_id] = []
    try:
        await call_py.leave_call(chat_id)
        await message.reply_text("Stream band kar diya aur VC leave kar li.")
    except Exception as e:
        await message.reply_text(f"Stop error: {e}")


async def main():
    await bot.start()
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        print("WEBHOOK CLEARED", flush=True)
    except Exception as e:
        print(f"WEBHOOK CLEAR ERR: {e}", flush=True)
    await assistant.start()
    await call_py.start()
    try:
        await bot.send_message(LOGGER_GROUP_ID, "Aizan VC Bot started successfully.")
    except Exception as e:
        print(f"LOGGER SEND ERROR: {e}", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
