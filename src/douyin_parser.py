"""抖音分享口令清洗、元数据解析（含账号/合集维度）与轻量音频/媒体提取模块。"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

# 模拟 iPhone Safari 请求头，便于稳定获取移动端分享页数据
MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 "
    "Mobile/15E148 Safari/604.1"
)

# 匹配常见抖音短链与长链
DOUYIN_URL_PATTERN = re.compile(
    r"https?://(?:v\.douyin\.com/[A-Za-z0-9_\-]+/?|"
    r"(?:www\.|m\.)?(?:douyin|iesdouyin)\.com/[^\s，。！\"'<>]+)"
)


@dataclass
class DouyinMedia:
    """解析后的抖音作品结构化信息与本地临时媒体文件。"""

    source_url: str
    item_id: str
    media_type: str  # "video" | "images" | "text_only"
    raw_desc: str = ""
    author: str = ""
    author_sec_uid: str = ""
    mix_id: str = ""
    mix_name: str = ""
    publish_time: str = ""
    digg_count: int = 0
    comment_count: int = 0
    collect_count: int = 0
    share_count: int = 0
    video_path: Optional[Path] = None
    raw_video_path: Optional[Path] = None  # 原始高清无水印视频路径（供截取高清 GIF 或可选留存）
    audio_path: Optional[Path] = None
    image_paths: list[Path] = field(default_factory=list)
    avatar_url: str = ""
    avatar_path: Optional[Path] = None
    work_dir: Optional[Path] = None

    def cleanup(self) -> None:
        """清理本次解析产生的临时下载目录。"""
        if self.work_dir and self.work_dir.exists():
            shutil.rmtree(self.work_dir, ignore_errors=True)


def extract_douyin_url(text: str) -> Optional[str]:
    """从整段抖音分享口令中提取出第一个有效抖音链接。"""
    if not text:
        return None
    match = DOUYIN_URL_PATTERN.search(text)
    if not match:
        return None
    return match.group(0).rstrip(".,，。！!？?）)]")


def extract_all_douyin_urls(text: str) -> list[str]:
    """从一段文本中提取全部去重后的抖音链接（支持单条消息一次发多条视频链接）。"""
    if not text:
        return []
    seen: set[str] = set()
    urls: list[str] = []
    for match in DOUYIN_URL_PATTERN.finditer(text):
        u = match.group(0).rstrip(".,，。！!？?）)]")
        if u and u not in seen:
            seen.add(u)
            urls.append(u)
    return urls


def _extract_item_id(url: str) -> tuple[Optional[str], bool]:
    """从重定向后的抖音 URL 中提取作品 ID，并判断是否为图文笔记。"""
    for pattern, is_note in (
        (r"/note/(\d+)", True),
        (r"/slides/(\d+)", True),
        (r"/video/(\d+)", False),
        (r"modal_id=(\d+)", False),
    ):
        m = re.search(pattern, url)
        if m:
            return m.group(1), is_note
    return None, False


def resolve_douyin_item_id(url: str) -> Optional[str]:
    """轻量解析抖音链接对应的唯一作品 ID（不下载视频，专门用于秒级去重）。"""
    item_id, _ = _extract_item_id(url)
    if item_id:
        return item_id
    headers = {"User-Agent": MOBILE_UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    try:
        with httpx.Client(headers=headers, follow_redirects=True, timeout=12.0) as client:
            resp = client.get(url)
            resolved_id, _ = _extract_item_id(str(resp.url))
            return resolved_id
    except Exception as exc:
        logger.debug("轻量解析抖音 item_id 失败: %s", exc)
        return None


def _parse_router_data(html: str) -> Optional[dict]:
    """从移动端分享页 HTML 中提取 window._ROUTER_DATA 内的作品详情对象。"""
    match = re.search(r"window\._ROUTER_DATA\s*=\s*(\{.*?\})\s*</script>", html, re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        logger.warning("解析 _ROUTER_DATA JSON 失败: %s", exc)
        return None

    loader_data = data.get("loaderData", {})
    for val in loader_data.values():
        if not isinstance(val, dict):
            continue
        video_info_res = val.get("videoInfoRes")
        if isinstance(video_info_res, dict):
            item_list = video_info_res.get("item_list") or []
            if item_list:
                return item_list[0]
    return None


def _compress_video_if_needed(video_path: Path, max_mb: int) -> tuple[Optional[Path], Optional[Path]]:
    """将视频压为适合多模态分析的轻量小视频（360p/2fps/清晰人声），同时提取纯音频做网络兜底与 ASR 输入。"""
    size_mb = video_path.stat().st_size / (1024 * 1024)
    ffmpeg_bin = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    if not Path(ffmpeg_bin).exists():
        logger.warning("未找到 ffmpeg，跳过压缩，直接上传原视频 (%.1fMB)", size_mb)
        return video_path, None

    # 无论视频大小，均提取一份极小的 MP3 音频（通常 <1MB），用于 ASR 语音转写或视频上传断连自动兜底
    audio_path = video_path.with_name("audio.mp3")
    audio_cmd = [
        ffmpeg_bin,
        "-y",
        "-i",
        str(video_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-acodec",
        "libmp3lame",
        "-b:a",
        "48k",
        str(audio_path),
    ]
    fallback_audio: Optional[Path] = None
    try:
        subprocess.run(audio_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
        if audio_path.exists() and audio_path.stat().st_size > 0:
            fallback_audio = audio_path
    except Exception as exc:
        logger.warning("提取兜底音频失败: %s", exc)

    compress_threshold = min(max_mb, 4)
    if size_mb <= compress_threshold:
        return video_path, fallback_audio

    compressed_path = video_path.with_name("compressed_360p.mp4")
    cmd = [
        ffmpeg_bin,
        "-y",
        "-i",
        str(video_path),
        "-vf",
        "scale=-2:360",
        "-r",
        "2",
        "-c:v",
        "libx264",
        "-crf",
        "32",
        "-preset",
        "veryfast",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "aac",
        "-b:a",
        "48k",
        str(compressed_path),
    ]
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        new_size_mb = compressed_path.stat().st_size / (1024 * 1024)
        logger.info("视频已压缩(多模态轻量版): %.1fMB -> %.2fMB", size_mb, new_size_mb)
        if new_size_mb <= 15:
            return compressed_path, fallback_audio
        logger.info("压缩后仍大于 15MB (%.1fMB)，自动改用纯音频上传", new_size_mb)
        return None, fallback_audio
    except Exception as exc:
        logger.warning("视频压缩失败，回退纯音频: %s", exc)
        return (None, fallback_audio) if fallback_audio else (video_path, None)


def _download_and_crop_avatar(
    client: httpx.Client,
    author_obj: dict,
    work_dir: Path,
) -> tuple[str, Optional[Path]]:
    """提取抖音作者头像链接，下载并裁剪为精致的 200x200 圆形透明 PNG 头像。"""
    avatar_url = ""
    for key in ("avatar_larger", "avatar_medium", "avatar_thumb"):
        block = author_obj.get(key)
        if isinstance(block, dict):
            urls = block.get("url_list") or []
            if urls:
                avatar_url = urls[0]
                break
    if not avatar_url:
        return "", None

    try:
        resp = client.get(avatar_url, timeout=15.0)
        if resp.status_code != 200 or not resp.content:
            return avatar_url, None
        raw_path = work_dir / "avatar_raw.jpg"
        raw_path.write_bytes(resp.content)

        ffmpeg_bin = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
        circle_path = work_dir / "avatar_circle.png"
        if Path(ffmpeg_bin).exists():
            cmd = [
                ffmpeg_bin,
                "-y",
                "-i",
                str(raw_path),
                "-vf",
                (
                    "scale=200:200:force_original_aspect_ratio=increase,"
                    "crop=200:200,format=rgba,"
                    "geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
                    "a='if(lte(hypot(X-100,Y-100),98),255,0)'"
                ),
                str(circle_path),
            ]
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            if circle_path.exists() and circle_path.stat().st_size > 0:
                return avatar_url, circle_path
        return avatar_url, raw_path
    except Exception as exc:
        logger.warning("下载或裁剪作者头像失败（不影响正文归档）: %s", exc)
        return avatar_url, None


def fetch_douyin_media(url: str, max_video_mb: int = 18, audio_only: bool = False) -> DouyinMedia:
    """解析抖音链接并提取媒体信息。

    Args:
        url: 抖音短链或作品链接
        max_video_mb: 视频自动压缩阈值（MB）
        audio_only: True 时不留存任何视频文件，仅流式提取极小 MP3 人声用于纯文案转写（用完即删）

    Returns:
        DouyinMedia 对象，使用完毕后调用 cleanup() 释放临时目录。
    """
    work_dir = Path(tempfile.mkdtemp(prefix="douyin_"))
    headers = {"User-Agent": MOBILE_UA, "Accept-Language": "zh-CN,zh;q=0.9"}

    try:
        with httpx.Client(headers=headers, follow_redirects=True, timeout=20.0) as client:
            resp = client.get(url)
            final_url = str(resp.url)
            item_id, is_note = _extract_item_id(final_url)
            if not item_id:
                item_id, is_note = _extract_item_id(url)
            if not item_id:
                raise RuntimeError(f"无法从链接中解析抖音作品 ID：{final_url}")

            share_kind = "note" if is_note else "video"
            share_url = f"https://www.iesdouyin.com/share/{share_kind}/{item_id}/"
            page_resp = client.get(share_url)
            item = _parse_router_data(page_resp.text)
            if not item and share_kind == "video":
                page_resp = client.get(f"https://www.iesdouyin.com/share/note/{item_id}/")
                item = _parse_router_data(page_resp.text)

            if not item:
                raise RuntimeError("抖音页面结构未返回作品信息（可能被风控或作品已删除/私密）。")

            raw_desc = (item.get("desc") or "").strip()
            author_obj = item.get("author") or {}
            author = (author_obj.get("nickname") or "").strip()
            author_sec_uid = (author_obj.get("sec_uid") or "").strip()
            mix_info = item.get("mix_info") or {}
            mix_id = str(mix_info.get("mix_id") or "").strip()
            mix_name = (mix_info.get("mix_name") or "").strip()
            create_ts = int(item.get("create_time") or 0)
            publish_time = (
                datetime.fromtimestamp(create_ts).strftime("%Y-%m-%d")
                if create_ts > 1_000_000_000
                else ""
            )
            stats = item.get("statistics") or {}
            avatar_url, avatar_path = _download_and_crop_avatar(client, author_obj, work_dir)

            media = DouyinMedia(
                source_url=url,
                item_id=item_id,
                media_type="text_only",
                raw_desc=raw_desc,
                author=author,
                author_sec_uid=author_sec_uid,
                mix_id=mix_id,
                mix_name=mix_name,
                publish_time=publish_time,
                digg_count=int(stats.get("digg_count") or 0),
                comment_count=int(stats.get("comment_count") or 0),
                collect_count=int(stats.get("collect_count") or 0),
                share_count=int(stats.get("share_count") or 0),
                avatar_url=avatar_url,
                avatar_path=avatar_path,
                work_dir=work_dir,
            )

            images = item.get("images") or []
            if images:
                saved_images: list[Path] = []
                for idx, img in enumerate(images[:10]):
                    url_list = img.get("url_list") or []
                    if not url_list:
                        continue
                    img_url = url_list[0]
                    try:
                        img_resp = client.get(img_url, timeout=20.0)
                        if img_resp.status_code == 200 and img_resp.content:
                            ext = ".webp" if "webp" in img_resp.headers.get("content-type", "") else ".jpg"
                            img_path = work_dir / f"slide_{idx + 1:02d}{ext}"
                            img_path.write_bytes(img_resp.content)
                            saved_images.append(img_path)
                    except Exception as exc:
                        logger.warning("下载第 %d 张图文图片失败: %s", idx + 1, exc)

                if saved_images:
                    media.media_type = "images"
                    media.image_paths = saved_images
                    return media

            video_obj = item.get("video") or {}
            play_addr = video_obj.get("play_addr") or {}
            url_list = play_addr.get("url_list") or []
            if not url_list:
                return media

            play_url = url_list[0].replace("playwm", "play")

            # 纯文案拉片模式：仅流式剥离极小 MP3 音轨供转写，不留存任何视频文件
            if audio_only:
                ffmpeg_bin = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
                audio_path = work_dir / f"audio_{item_id}.mp3"
                extracted_ok = False
                if Path(ffmpeg_bin).exists():
                    try:
                        with client.stream("GET", play_url, timeout=20.0) as probe_resp:
                            direct_url = str(probe_resp.url)
                        subprocess.run(
                            [
                                ffmpeg_bin,
                                "-y",
                                "-user_agent",
                                MOBILE_UA,
                                "-i",
                                direct_url,
                                "-vn",
                                "-ac",
                                "1",
                                "-ar",
                                "16000",
                                "-acodec",
                                "libmp3lame",
                                "-b:a",
                                "48k",
                                str(audio_path),
                            ],
                            check=True,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=90,
                        )
                        if audio_path.exists() and audio_path.stat().st_size > 0:
                            extracted_ok = True
                    except Exception as exc:
                        logger.info("ffmpeg 直链剥离音频失败，回退临时流提取后即删: %s", exc)

                if not extracted_ok:
                    tmp_mp4 = work_dir / f"tmp_{item_id}.mp4"
                    with client.stream("GET", play_url, timeout=60.0) as v_resp:
                        v_resp.raise_for_status()
                        with tmp_mp4.open("wb") as fp:
                            for chunk in v_resp.iter_bytes(chunk_size=1024 * 256):
                                fp.write(chunk)
                    try:
                        if Path(ffmpeg_bin).exists():
                            subprocess.run(
                                [
                                    ffmpeg_bin,
                                    "-y",
                                    "-i",
                                    str(tmp_mp4),
                                    "-vn",
                                    "-ac",
                                    "1",
                                    "-ar",
                                    "16000",
                                    "-acodec",
                                    "libmp3lame",
                                    "-b:a",
                                    "48k",
                                    str(audio_path),
                                ],
                                check=True,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                timeout=90,
                            )
                    finally:
                        if tmp_mp4.exists():
                            try:
                                tmp_mp4.unlink()
                            except OSError:
                                pass

                if audio_path.exists() and audio_path.stat().st_size > 0:
                    media.media_type = "video"
                    media.audio_path = audio_path
                return media

            raw_video_path = work_dir / f"douyin_{item_id}.mp4"
            with client.stream("GET", play_url, timeout=60.0) as v_resp:
                v_resp.raise_for_status()
                with raw_video_path.open("wb") as fp:
                    for chunk in v_resp.iter_bytes(chunk_size=1024 * 256):
                        fp.write(chunk)

            final_video, fallback_audio = _compress_video_if_needed(raw_video_path, max_mb=max_video_mb)
            media.media_type = "video"
            media.video_path = final_video
            media.raw_video_path = raw_video_path
            media.audio_path = fallback_audio
            return media
    except Exception:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
