import os
import re
import sys
import subprocess
from pathlib import Path

import requests
from urllib.parse import urlparse

OUTDIR = Path.home() / "Desktop" / "IG_Downloads"
OUTDIR.mkdir(parents=True, exist_ok=True)

# Session fallback chỉ dùng khi link lỗi private/hết hạn/bị chặn
INSTAGRAM_COOKIES = "61970863406%3AbgtMb82DWn6m40%3A20%3AAYjYjU5K3Hec6S7G7tWhqQchgD8H_r17KYiZPRu89A"

IG_RE = re.compile(r"https?://(?:www\.)?instagram\.com/(?:reel|reels|p)/[^\s]+", re.IGNORECASE)


def is_unavailable_page(url: str) -> bool:
    headers = {"User-Agent": "Mozilla/5.0", "Accept-Language": "vi,en-US;q=0.9"}
    try:
        r = requests.get(url, headers=headers, timeout=15)
    except requests.RequestException:
        return False

    t = (r.text or "").lower()
    signs = [
        "rất tiếc, trang này hiện không khả dụng",
        "sorry, this page isn't available",
        "liên kết bạn theo dõi có thể bị hỏng",
        "the link you followed may be broken",
        "page isn't available",
    ]
    return any(s in t for s in signs)


def normalize_url(url: str) -> str:
    raw = url.strip().split("#")[0]
    m = re.search(r"instagram\.com/(reel|reels|p)/([^/]+)/?", raw, re.IGNORECASE)
    if not m:
        return raw
    base = f"https://www.instagram.com/{m.group(1).lower()}/{m.group(2)}/"

    # Giữ lại img_index nếu có (carousel)
    q = ""
    mq = re.search(r"[?&]img_index=(\d+)", raw, re.IGNORECASE)
    if mq:
        q = f"?img_index={mq.group(1)}"
    return base + q


def get_img_index(url: str) -> int | None:
    m = re.search(r"[?&]img_index=(\d+)", url, re.IGNORECASE)
    if not m:
        return None
    try:
        v = int(m.group(1))
        return v if v > 0 else None
    except Exception:
        return None


def _shortcode_from_url(url: str) -> str:
    u = url.split("?")[0]
    m = re.search(r"instagram\.com/(?:reel|reels|p)/([^/]+)/?", u, re.IGNORECASE)
    return m.group(1) if m else "unknown"


def _render_bar(percent_float: float, width: int = 24) -> str:
    if percent_float < 0:
        percent_float = 0
    if percent_float > 100:
        percent_float = 100
    filled = int((percent_float / 100.0) * width)
    return "[" + ("█" * filled) + ("-" * (width - filled)) + f"] {percent_float:5.1f}%"


def _run_ytdlp(cmd: list[str]):
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    last_err = ""
    last_pct = -1.0

    try:
        for line in proc.stdout:
            s = line.strip()
            m = re.search(r"(\d{1,3}(?:\.\d+)?)%", s)
            if m:
                pct = float(m.group(1))
                if abs(pct - last_pct) >= 0.1:
                    last_pct = pct
                    bar = _render_bar(pct)
                    print(f"\rLoading {bar}", end="", flush=True)
            if "error" in s.lower():
                last_err = s
        proc.wait(timeout=300)
    except Exception:
        proc.kill()
        raise

    if last_pct >= 0:
        print()  # xuống dòng sau progress
    return proc.returncode, last_err


def _extract_og_image(html: str) -> str:
    m = re.search(r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)["\']', html, re.IGNORECASE)
    return m.group(1) if m else ""


def _download_image_fallback(clean_url: str, link_dir: Path) -> int:
    # fallback cho bài /p/ khi yt-dlp trả entries rỗng
    if "/p/" not in clean_url.lower():
        return 0

    ua = {"User-Agent": "Mozilla/5.0", "Accept-Language": "vi,en-US;q=0.9"}
    found = []
    for i in range(1, 31):
        url_i = f"{clean_url.split('?')[0]}?img_index={i}"
        try:
            r = requests.get(url_i, headers=ua, timeout=15)
            if r.status_code >= 400:
                break
            img = _extract_og_image(r.text)
            if not img:
                break
            if img in found:
                break
            found.append(img)
        except requests.RequestException:
            break

    # nếu không quét được kiểu img_index, thử ảnh đầu tiên của URL gốc
    if not found:
        try:
            r = requests.get(clean_url, headers=ua, timeout=15)
            img = _extract_og_image(r.text)
            if img:
                found = [img]
        except requests.RequestException:
            pass

    count = 0
    for idx, img_url in enumerate(found, start=1):
        try:
            rr = requests.get(img_url, headers=ua, timeout=30)
            if rr.status_code == 200 and rr.content:
                p = link_dir / f"{idx:02d}_image.jpg"
                p.write_bytes(rr.content)
                count += 1
        except requests.RequestException:
            continue
    return count


def download_one(url: str):
    clean = normalize_url(url)
    if not IG_RE.search(clean):
        print("❌ URL không hợp lệ.")
        return

    if is_unavailable_page(clean):
        print("Rất tiếc, trang này hiện không khả dụng.")
        return

    shortcode = _shortcode_from_url(clean)
    link_dir = OUTDIR / shortcode
    link_dir.mkdir(parents=True, exist_ok=True)

    # Tải tạm vào link_dir, sau đó phân loại:
    # - chỉ video: chuyển video ra OUTDIR (không giữ folder)
    # - có ảnh: giữ trong folder shortcode
    outtmpl = str(link_dir / "%(autonumber)02d_%(title).80s_%(id)s.%(ext)s")
    cookies_file = os.getenv("INSTAGRAM_COOKIES_FILE", "").strip()
    # ưu tiên cookies.txt nếu có (ổn định nhất)

    normal_variants = []
    if cookies_file:
        normal_variants += [
            ["yt-dlp", "--cookies", cookies_file],
            [sys.executable, "-m", "yt_dlp", "--cookies", cookies_file],
        ]
    normal_variants += [
        ["yt-dlp", "--cookies-from-browser", "chrome"],
        ["yt-dlp", "--cookies-from-browser", "edge"],
        ["yt-dlp", "--cookies-from-browser", "firefox"],
        [sys.executable, "-m", "yt_dlp", "--cookies-from-browser", "chrome"],
        [sys.executable, "-m", "yt_dlp", "--cookies-from-browser", "edge"],
        ["yt-dlp"],
        [sys.executable, "-m", "yt_dlp"],
    ]

    common = [
        "--retries", "2",
        "--fragment-retries", "2",
        "--socket-timeout", "30",
        "--no-warnings",
        "--yes-playlist",  # post carousel coi như playlist
        "-o", outtmpl,
    ]

    # Nếu link có ?img_index=N thì chỉ tải đúng item N
    img_index = get_img_index(clean)
    if img_index is not None:
        common += ["--playlist-items", str(img_index)]

    common += [clean]

    ok = False
    err = ""

    if img_index is not None:
        print(f"ℹ️ Phát hiện img_index={img_index} -> chỉ tải ảnh/video số {img_index} trong bài.")

    # 1) chạy bình thường trước
    for base in normal_variants:
        try:
            code, run_err = _run_ytdlp([*base, *common, "--newline"])
            if code == 0:
                ok = True
                break
            err = run_err or "yt-dlp failed"
        except Exception as e:
            err = str(e)

    # 2) nếu vẫn fail thì thử sessionid fallback
    low_err = (err or "").lower()
    if (not ok) and INSTAGRAM_COOKIES:
        session_variants = [
            ["yt-dlp", "--add-header", f"Cookie: sessionid={INSTAGRAM_COOKIES}"],
            [sys.executable, "-m", "yt_dlp", "--add-header", f"Cookie: sessionid={INSTAGRAM_COOKIES}"],
        ]
        for base in session_variants:
            try:
                code, run_err = _run_ytdlp([*base, *common, "--newline"])
                if code == 0:
                    ok = True
                    break
                err = run_err or "yt-dlp failed"
            except Exception as e:
                err = str(e)

    if ok:
        files = sorted([p for p in link_dir.glob("*") if p.is_file()])
        imgs = [p for p in files if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}]
        vids = [p for p in files if p.suffix.lower() in {".mp4", ".mov", ".webm", ".mkv"}]

        # yt-dlp đôi khi trả code 0 nhưng IG không trả media thật -> fallback ảnh cho /p/
        if not imgs and not vids:
            got = _download_image_fallback(clean, link_dir)
            files = sorted([p for p in link_dir.glob("*") if p.is_file()])
            imgs = [p for p in files if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}]
            vids = [p for p in files if p.suffix.lower() in {".mp4", ".mov", ".webm", ".mkv"}]
            if got <= 0 and not imgs and not vids:
                try:
                    if not any(link_dir.iterdir()):
                        link_dir.rmdir()
                except Exception:
                    pass
                print("❌ Không lấy được dữ liệu media từ link này (có thể private/hết hạn/bị chặn).")
                return

        # Nếu chỉ có video => không giữ folder, chuyển ra OUTDIR
        if vids and not imgs:
            moved = []
            for v in vids:
                target = OUTDIR / v.name
                if target.exists():
                    target = OUTDIR / f"{v.stem}_{shortcode}{v.suffix}"
                v.replace(target)
                moved.append(target)
            try:
                if not any(link_dir.iterdir()):
                    link_dir.rmdir()
            except Exception:
                pass

            print(f"✅ Đã tải xong video. Lưu tại: {OUTDIR}")
            print(f"🎬 Video đã tải: {len(moved)} file")
        else:
            # Có ảnh => giữ trong folder để gom nhóm
            print(f"✅ Đã tải xong. Lưu tại: {link_dir}")
            if imgs:
                print(f"🖼️ Ảnh đã tải: {len(imgs)} file")
            if vids:
                print(f"🎬 Video đã tải: {len(vids)} file")
    else:
        # fallback ảnh cho post /p/
        got = _download_image_fallback(clean, link_dir)
        if got > 0:
            print(f"✅ Fallback ảnh thành công. Lưu tại: {link_dir}")
            print(f"🖼️ Ảnh đã tải: {got} file")
            return

        low = err.lower()
        if "empty media response" in low or "private" in low or "403" in low or "401" in low:
            print("❌ Không lấy được dữ liệu media. Link có thể private/hết hạn hoặc thiếu cookie đăng nhập.")
            print("👉 Nếu đã đăng nhập IG trên trình duyệt, thử lại. Có thể set INSTAGRAM_COOKIES_FILE để ổn định hơn.")
        else:
            print(f"❌ Tải lỗi: {err}")


if __name__ == "__main__":
    print("=== IG Downloader (Python only) ===")
    print(f"Lưu file tại: {OUTDIR}")
    print("Chọn chế độ: A = tải nhiều link | B = tải 1 link | EXIT = thoát")

    while True:
        try:
            mode = input("\nChọn chế độ (A/B): ").strip().upper()
        except (KeyboardInterrupt, EOFError):
            print("\nThoát.")
            sys.exit(0)

        if mode == "EXIT":
            print("Thoát.")
            break

        if mode == "B":
            u = input("Nhập URL: ").strip()
            if not u:
                continue
            if u.upper() == "EXIT":
                print("Thoát.")
                break
            download_one(u)
            continue

        if mode == "A":
            print("Nhập nhiều link (mỗi dòng 1 link). Để trống dòng và Enter để bắt đầu tải.")
            links = []
            while True:
                line = input("URL: ").strip()
                if line == "":
                    break
                if line.upper() == "EXIT":
                    print("Thoát.")
                    sys.exit(0)
                links.append(line)

            if not links:
                print("⚠️ Chưa nhập link nào.")
                continue

            print(f"\nBắt đầu tải {len(links)} link...")
            for i, link in enumerate(links, start=1):
                print(f"\n--- [{i}/{len(links)}] ---")
                download_one(link)
            print("\n✅ Hoàn tất danh sách link.")
            continue

        print("⚠️ Chỉ nhập A, B hoặc EXIT.")
