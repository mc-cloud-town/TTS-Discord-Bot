import asyncio
import os
from tempfile import NamedTemporaryFile
from typing import NamedTuple, Optional
from disnake import FFmpegPCMAudio, VoiceClient, VoiceState

from utils.logger import logger


class AudioItem(NamedTuple):
    audio_data: bytes
    voice_state: VoiceState
    text: str
    guild_id: int


class AudioQueue:
    def __init__(self):
        self._log = logger
        self._queues: dict[int, asyncio.Queue] = {}
        self._play_tasks: dict[int, asyncio.Task] = {}

    def get_queue(self, guild_id: int) -> asyncio.Queue:
        if guild_id not in self._queues:
            self._queues[guild_id] = asyncio.Queue()
        return self._queues[guild_id]

    async def add_to_queue(self, item: AudioItem):
        self._log.debug("add to queue")
        queue = self.get_queue(item.guild_id)
        await queue.put(item)

        task = self._play_tasks.get(item.guild_id)
        if task is None or task.done():
            self._log.debug("start to play audio")
            self._play_tasks[item.guild_id] = asyncio.create_task(
                self._play_loop(item.guild_id)
            )

    async def _ensure_voice_client(self, channel) -> Optional[VoiceClient]:
        guild = channel.guild
        vc: Optional[VoiceClient] = guild.voice_client
        if vc is not None and not vc.is_connected():
            self._log.warning("偵測到殘留 voice client，強制清理")
            try:
                await vc.disconnect(force=True)
            except Exception as e:
                self._log.warning(f"清理 voice client 失敗: {e}")
            vc = None
            await asyncio.sleep(0.5)
        if vc is None:
            try:
                vc = await channel.connect(timeout=20, reconnect=True)
            except Exception as e:
                self._log.error(f"連接語音頻道失敗: {e}")
                return None
        if vc.channel != channel:
            try:
                await vc.move_to(channel)
            except Exception as e:
                self._log.error(f"移動語音頻道失敗: {e}")
                return None
        if not vc.is_connected():
            self._log.error("voice client 最終仍未連線，放棄")
            return None
        return vc

    async def _play_loop(self, guild_id: int):
        queue = self.get_queue(guild_id)

        while not queue.empty():
            item: AudioItem = await queue.get()
            try:
                vc = await self._ensure_voice_client(item.voice_state.channel)
                if vc is None:
                    self._log.warning("語音不可用，丟棄此音訊")
                else:
                    await self.__run_player(item.audio_data, vc)
            except Exception as e:
                self._log.error(f"播放循環錯誤: {e}")
            finally:
                queue.task_done()

            await asyncio.sleep(1)

    # ---------------------------------------------------------------- player
    async def __run_player(self, audio_data: bytes, voice_client: VoiceClient):
        if not voice_client.is_connected():
            raise RuntimeError("播放前 voice client 已斷線")
        with NamedTemporaryFile(delete=False, suffix=".wav") as temp_file:
            temp_file.write(audio_data)
            temp_path = temp_file.name
        done = asyncio.Event()

        def after_playing(error):
            if error:
                self._log.error(f"Playback error: {error}")
            voice_client.loop.call_soon_threadsafe(done.set)

        try:
            if voice_client.is_playing():
                voice_client.stop()
            voice_client.play(FFmpegPCMAudio(temp_path), after=after_playing)
            self._log.info(f"Started playing: {temp_path}")
            await done.wait()
        finally:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
            self._log.info("Finished playing and cleaned up temp file.")

    # ---------------------------------------------------------------- clear
    def clear(self, guild_id: int):
        self._queues[guild_id] = asyncio.Queue()
        task = self._play_tasks.get(guild_id)
        if task is not None and not task.done():
            task.cancel()
