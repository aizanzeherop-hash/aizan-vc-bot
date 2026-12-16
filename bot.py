import asyncio
import os
from pyrogram import Client, filters
from pyrogram.types import Message
from pytgcalls import PyTgCalls
from pytgcalls.types import AudioPiped, AudioQuality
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


async def get_audio_url(query: str) -> tuple[str, str]:
    loop = asyncio.get_running_loop()

    def _extract():
        with yt_dlp.YoutubeDL(YDL_OPTS) as ydl:
            info = ydl.extract_info(query, download=False)
            if "entries" in info and info["entries"]:
                info = info["entries"][0]
            return info["url"], info.get("title", "Audio")

    return await loop.run_in_executor(None, _extract)


@bot.on_message(filters.command("start") & filters.private)
async def start_cmd(_, message: Message):
    await message.reply_text(
        "Aizan VC Bot online hai.\n"
        "Group VC mein gaana chalane ke liye group mein `/play <song name or link>` bhejein."
    )


@bot.on_message(filters.command("play") & filters.group)
async def play_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: `/play <song name or YouTube link>`")
        return

    query = " ".join(message.command[1:])
    status_msg = await message.reply_text("Search aur stream taiyar ho raha hai...")
    try:
        stream_url, title = await get_audio_url(query)
        await call_py.join_group_call(
            message.chat.id,
            AudioPiped(stream_url, AudioQuality.HIGH),
        )
        await status_msg.edit_text(f"Playing in VC: **{title}**")
        await bot.send_message(
            LOGGER_GROUP_ID,
            f"VC Play | Chat: `{message.chat.id}` | By: `{message.from_user.id}` | Title: {title}",
        )
    except Exception as e:
        await status_msg.edit_text(f"Error: `{e}`")


@bot.on_message(filters.command("stop") & filters.group)
async def stop_cmd(_, message: Message):
    try:
        await call_py.leave_group_call(message.chat.id)
        await message.reply_text("VC se leave kar diya.")
    except Exception as e:
        await message.reply_text(f"Stop error: `{e}`")


async def main():
    await bot.start()
    await assistant.start()
    await call_py.start()
    try:
        await bot.send_message(LOGGER_GROUP_ID, "Aizan VC Bot started successfully.")
    except Exception as e:
        print(f"Logger send warning: {e}")
    print("Aizan VC Bot is running...")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
