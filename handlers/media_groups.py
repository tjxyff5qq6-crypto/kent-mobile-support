import asyncio
import logging
from collections import OrderedDict

from aiogram.types import InputMediaDocument, InputMediaPhoto, InputMediaVideo, Message

logger = logging.getLogger(__name__)


def attachment(message: Message):
    if message.photo:
        return message.photo[-1].file_id, "photo"
    if message.video:
        return message.video.file_id, "video"
    if message.document:
        return message.document.file_id, "document"
    return None, None


class AlbumCollector:
    """Collect Telegram media-group updates before processing the whole album."""

    def __init__(self, quiet_period: float = 0.8):
        self.quiet_period = quiet_period
        self._groups = {}
        self._tasks = set()
        self._chat_tasks = {}
        self._lock = asyncio.Lock()

    async def add(self, message: Message, processor) -> None:
        key = (message.chat.id, message.media_group_id)
        async with self._lock:
            group = self._groups.get(key)
            if group is None:
                group = {
                    "messages": {},
                    "event": asyncio.Event(),
                    "processor": processor,
                    "task": None,
                }
                self._groups[key] = group
                task = asyncio.create_task(self._collect(key, group))
                group["task"] = task
                self._tasks.add(task)
                self._chat_tasks.setdefault(message.chat.id, set()).add(task)
                task.add_done_callback(self._tasks.discard)
                task.add_done_callback(
                    lambda done, chat_id=message.chat.id: self._discard_chat_task(chat_id, done)
                )
            group["messages"][message.message_id] = message
            group["event"].set()

    def _discard_chat_task(self, chat_id: int, task: asyncio.Task) -> None:
        tasks = self._chat_tasks.get(chat_id)
        if tasks is None:
            return
        tasks.discard(task)
        if not tasks:
            self._chat_tasks.pop(chat_id, None)

    async def flush_chat(self, chat_id: int) -> None:
        """Wait for all already-received albums in a chat to finish processing."""
        tasks = list(self._chat_tasks.get(chat_id, ()))
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _collect(self, key, group) -> None:
        try:
            while True:
                await group["event"].wait()
                group["event"].clear()
                await asyncio.sleep(self.quiet_period)
                async with self._lock:
                    if group["event"].is_set():
                        continue
                    if self._groups.get(key) is not group:
                        return
                    messages = [
                        group["messages"][message_id]
                        for message_id in sorted(group["messages"])
                    ]
                    self._groups.pop(key, None)
                if messages:
                    await group["processor"](messages)
                return
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Could not process Telegram media group %s", key)


async def send_attachments(
    bot,
    chat_id: int,
    messages: list[Message],
    caption: str,
    reply_to_message_id: int | None = None,
) -> tuple[int | None, bool]:
    """Forward same-type media as albums; return first message ID and caption status."""
    groups = OrderedDict()
    for message in messages:
        file_id, file_type = attachment(message)
        if file_id and file_type in ("photo", "video", "document"):
            groups.setdefault(file_type, []).append(file_id)

    first_message_id = None
    caption_attached = False
    for file_type, file_ids in groups.items():
        group_caption = caption if not caption_attached and caption else None
        if len(file_ids) == 1:
            if file_type == "photo":
                sent = await bot.send_photo(
                    chat_id, file_ids[0], caption=group_caption,
                    reply_to_message_id=reply_to_message_id,
                )
            elif file_type == "video":
                sent = await bot.send_video(
                    chat_id, file_ids[0], caption=group_caption,
                    reply_to_message_id=reply_to_message_id,
                )
            else:
                sent = await bot.send_document(
                    chat_id, file_ids[0], caption=group_caption,
                    reply_to_message_id=reply_to_message_id,
                )
            sent_messages = [sent]
        elif file_type == "photo":
            media = [
                InputMediaPhoto(media=file_id, caption=group_caption if index == 0 else None)
                for index, file_id in enumerate(file_ids)
            ]
            sent_messages = await bot.send_media_group(
                chat_id, media=media, reply_to_message_id=reply_to_message_id,
            )
        elif file_type == "video":
            media = [
                InputMediaVideo(media=file_id, caption=group_caption if index == 0 else None)
                for index, file_id in enumerate(file_ids)
            ]
            sent_messages = await bot.send_media_group(
                chat_id, media=media, reply_to_message_id=reply_to_message_id,
            )
        else:
            media = [
                InputMediaDocument(media=file_id, caption=group_caption if index == 0 else None)
                for index, file_id in enumerate(file_ids)
            ]
            sent_messages = await bot.send_media_group(
                chat_id, media=media, reply_to_message_id=reply_to_message_id,
            )

        if sent_messages:
            if first_message_id is None:
                first_message_id = sent_messages[0].message_id
            if group_caption:
                caption_attached = True

    return first_message_id, caption_attached


album_collector = AlbumCollector()
