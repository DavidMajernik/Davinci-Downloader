# -*- coding: utf-8 -*-
"""
Direct Downloader for DaVinci Resolve (Windows)
===============================================
Run it inside Resolve:  Workspace > Scripts > Direct Downloader

Paste a YouTube, Spotify or Instagram link, choose MP4 or MP3, and the file is
downloaded, imported into a "Downloads" bin and placed on the current timeline.
Only use it for content you own or have permission to use.

HOW THE FILE IS ORGANISED
  1. Settings and constants
  2. Small helpers (file names, log file, saved settings)
  3. Recognising links
  4. Turning tool errors into plain English
  5. Background work without freezing (subprocess + timer)
  6. Installing and updating the helper tools
  7. Downloading (yt-dlp, spotDL) and converting (ffmpeg)
  8. Resolve: importing and timeline placement
  9. The complete download job
 10. The popup window

WHY THERE ARE NO THREADS: while Resolve's UI loop waits for an event it blocks
every other Python thread in the script, so a thread reading a download's output
would stall. Each helper program therefore writes to a log file, and a UI timer
reads what is new a few times a second. Long jobs are written as Python
generators: every "yield" hands control back to the window.
"""

import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import zipfile
from collections import Counter
from hashlib import sha256
from urllib.parse import parse_qs, urlparse


# =============================================================================
# 1. SETTINGS AND CONSTANTS
# =============================================================================

APP_NAME = "Direct Downloader"
WINDOW_ID = "com.resolvedirectdownloader.main"
BIN_NAME = "Downloads"              # Media Pool bin that receives the files

APP_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"),
                       "ResolveDirectDownloader")
TOOLS_DIR = os.path.join(APP_DIR, "tools")
SETTINGS_FILE = os.path.join(APP_DIR, "settings.json")
MANIFEST_FILE = os.path.join(TOOLS_DIR, "installed.json")
LOG_FILE = os.path.join(APP_DIR, "log.txt")

YTDLP = os.path.join(TOOLS_DIR, "yt-dlp.exe")
DENO = os.path.join(TOOLS_DIR, "deno.exe")
FFMPEG = os.path.join(TOOLS_DIR, "ffmpeg.exe")
FFPROBE = os.path.join(TOOLS_DIR, "ffprobe.exe")
SPOTDL = os.path.join(TOOLS_DIR, "spotdl.exe")

# curl is part of Windows 10 (1803 and later) and Windows 11.
CURL = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "curl.exe")

# Official GitHub projects. yt-dlp needs Deno to solve YouTube's JavaScript
# challenges; the official yt-dlp.exe already contains the solver scripts.
# ffmpeg.org publishes no .exe files, so this uses the builds that the yt-dlp
# project itself publishes and recommends.
TOOLS = {
    "yt-dlp": {"repo": "yt-dlp/yt-dlp", "asset": r"^yt-dlp\.exe$",
               "files": ["yt-dlp.exe"]},
    "Deno": {"repo": "denoland/deno", "asset": r"^deno-x86_64-pc-windows-msvc\.zip$",
             "files": ["deno.exe"]},
    # A new ffmpeg build appears every day, so "Check for updates" only replaces
    # it (a 200 MB download) when the installed copy is older than this.
    "ffmpeg": {"repo": "yt-dlp/FFmpeg-Builds", "asset": r"^ffmpeg-master-latest-win64-gpl\.zip$",
               "files": ["ffmpeg.exe", "ffprobe.exe"], "min_age_days": 60},
    "spotDL": {"repo": "spotDL/spotify-downloader", "asset": r"^spotdl-[\d.]+-win32\.exe$",
               "files": ["spotdl.exe"]},
}

FORMATS = ["MP4 (video)", "MP3 (audio)"]
QUALITY = {
    "mp4": [("Best available", None), ("4K (2160p)", 2160), ("1440p", 1440),
            ("1080p", 1080), ("720p", 720), ("480p", 480)],
    "mp3": [("320 kbps", 320), ("256 kbps", 256), ("192 kbps", 192), ("128 kbps", 128)],
}
# Where a file goes: (key, text in the window, prefix added to the file name).
DESTINATIONS = [("music", "Music library (file name starts with musik_)", "musik_"),
                ("sfx", "Sound effects library (file name starts with sound_)", "sound_"),
                ("project", "This project only (no prefix)", "")]
LOGIN_MODES = [("none", "No login (public posts only)"),
               ("browser", "Use cookies from browser"),
               ("file", "Use cookies.txt file")]
BROWSERS = ["firefox", "chrome", "edge", "brave", "opera", "vivaldi"]

DEFAULT_SETTINGS = {
    "format": "mp4", "quality_mp4": "1080p", "quality_mp3": "320 kbps",
    "login_mode": "none", "browser": "firefox", "cookie_file": "",
    "destination": "project",
    "folder_music": "", "folder_sfx": "",
    "project_folders": {},          # project id -> folder, only where one was chosen by hand
}

SPOTIFY_BATCH = 4                   # songs spotDL works on at the same time
MAX_PATH_LENGTH = 240               # Windows' classic limit is 260
STANDARD_FPS = [(24000, 1001), (24, 1), (25, 1), (30000, 1001), (30, 1), (48, 1),
                (50, 1), (60000, 1001), (60, 1), (100, 1), (120000, 1001), (120, 1)]

COOKIE_HELP = (
    "Windows would not let the downloader read that browser's cookies. Chrome, Edge and "
    "other Chromium browsers lock them on purpose, so this is not something you did wrong.\n"
    "Option A - Firefox: install Firefox, log in to instagram.com in it, close Firefox, "
    "then choose 'Use cookies from browser' and 'firefox' here.\n"
    "Option B - cookies.txt: in your browser install the extension 'Get cookies.txt LOCALLY', "
    "open instagram.com while logged in, click the extension and Export, then choose "
    "'Use cookies.txt file' here and pick that file. Treat the file like a password.")


class UserError(Exception):
    """A problem explained in plain English; shown in the log as it is."""


class Cancelled(Exception):
    """The Cancel button was pressed or the window was closed."""


# =============================================================================
# 2. SMALL HELPERS
# =============================================================================

def file_log(text):
    """Append to the troubleshooting log on disk. Never raises."""
    try:
        os.makedirs(APP_DIR, exist_ok=True)
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 2000000:
            os.remove(LOG_FILE)
        with open(LOG_FILE, "a", encoding="utf-8", errors="replace") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + str(text) + "\n")
    except OSError:
        pass


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(temp, path)


def load_settings():
    settings = dict(DEFAULT_SETTINGS)
    settings.update({k: v for k, v in read_json(SETTINGS_FILE, {}).items()
                     if k in DEFAULT_SETTINGS and isinstance(v, type(DEFAULT_SETTINGS[k]))})
    settings["project_folders"] = dict(settings["project_folders"])
    if settings["destination"] not in [key for key, _, _ in DESTINATIONS]:
        settings["destination"] = "project"
    return settings


def safe_filename(name, fallback="download"):
    """Remove everything Windows does not allow in a file name."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', " ", str(name or ""))
    name = re.sub(r"\s+", " ", name).strip(" .")
    if re.match(r"^(con|prn|aux|nul|com\d|lpt\d)(\.|$)", name, re.I):
        name = "_" + name
    return name or fallback


def unique_path(folder, name, ext):
    """A path in folder that does not exist yet and stays within path limits."""
    room = min(150, MAX_PATH_LENGTH - len(os.path.abspath(folder)) - len(ext) - 8)
    if room < 10:
        raise UserError("The download folder's path is too long for Windows. "
                        "Please choose a folder closer to the drive, such as D:\\Downloads.")
    base = safe_filename(name)[:room].rstrip(" .") or "download"
    path, n = os.path.join(folder, base + ext), 2
    while os.path.exists(path):
        path = os.path.join(folder, "%s (%d)%s" % (base, n, ext))
        n += 1
    return path


def fallback_folder():
    return os.path.join(os.environ.get("USERPROFILE") or os.path.expanduser("~"),
                        "Videos", "Resolve Downloads")


def format_size(num):
    return "%.1f MB" % (num / 1048576.0) if num < 1073741824 else "%.2f GB" % (num / 1073741824.0)


# =============================================================================
# 3. RECOGNISING LINKS
# =============================================================================

def classify_url(text):
    """
    Work out what a link is, from its address alone (no internet needed).
      platform:  YouTube / Spotify / Instagram / Unsupported
      multi:     the link is (or may be) a playlist, album or carousel
      only_list: the link is nothing but a list (as opposed to a video that was
                 opened from a playlist)
      note:      a short explanation for the window
    """
    result = {"platform": "Unsupported", "multi": False, "only_list": False,
              "note": "", "url": (text or "").strip()}
    url = result["url"]
    if not url:
        result["platform"] = ""
        return result

    match = re.match(r"^spotify:(track|album|playlist):([A-Za-z0-9]+)$", url)
    if match:
        url = "https://open.spotify.com/%s/%s" % match.groups()
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    if re.search(r"\s", url):
        result["note"] = "That does not look like a single link."
        return result
    try:
        parts = urlparse(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return result
    path = [p for p in parts.path.split("/") if p]
    query = parse_qs(parts.query)
    result["url"] = url

    def is_host(*names):
        return any(host == n or host.endswith("." + n) for n in names)

    if is_host("youtube.com", "youtu.be", "youtube-nocookie.com"):
        list_id = query.get("list", [""])[0]
        # "RD..." lists are endless automatic mixes, except RDCLAK (real playlists).
        real_list = bool(list_id) and (not list_id.startswith("RD") or list_id.startswith("RDCLAK"))
        has_video = (is_host("youtu.be") and bool(path)) or "v" in query or (
            len(path) > 1 and path[0] in ("shorts", "live", "embed", "v"))
        if not has_video and not (path[:1] == ["playlist"] and real_list):
            result["note"] = "Paste the link of one video or one playlist, not a channel or search page."
            return result
        result.update(platform="YouTube", multi=real_list, only_list=real_list and not has_video)
        if real_list and has_video:
            result["note"] = "This video belongs to a playlist. Tick the box below to get all of it."

    elif is_host("spotify.com"):
        if path and path[0].startswith("intl-"):
            path = path[1:]
        kind = path[0] if len(path) > 1 else ""
        if kind not in ("track", "album", "playlist"):
            result["note"] = "Only Spotify tracks, albums and playlists work (not podcasts or artists)."
            return result
        result.update(platform="Spotify", multi=kind != "track", only_list=kind != "track",
                      url="https://open.spotify.com/%s/%s" % (kind, path[1]))

    elif is_host("spotify.link", "spotify.app.link"):
        result["note"] = ("Short Spotify links do not work. Open it in your browser and copy the "
                          "full open.spotify.com address.")

    elif is_host("instagram.com"):
        kinds = [p for p in path if p in ("p", "reel", "reels", "tv", "stories", "share")]
        if not kinds or path[-1] == kinds[0]:
            result["note"] = "Paste the link of one Instagram post, reel or story."
            return result
        result.update(platform="Instagram", multi=kinds[0] in ("p", "share"))
        if result["multi"]:
            result["note"] = "If this post is a carousel, tick the box below to get every video in it."

    else:
        result["note"] = "Only YouTube, Spotify and Instagram links work."
    return result


# =============================================================================
# 4. TURNING TOOL ERRORS INTO PLAIN ENGLISH
# =============================================================================

UPDATE_HINT = "The site may have changed. Press 'Check for updates', then try again."

ERROR_PATTERNS = [
    (r"could not copy .*cookie|failed to decrypt|decrypt.*dpapi|app.?bound", COOKIE_HELP),
    (r"could not find .*cookies? database|unsupported browser",
     "No cookies were found for that browser. Choose the browser in which you are logged in to "
     "Instagram, or use a cookies.txt file instead."),
    (r"netscape format|invalid length .*cookie|cookieloaderror",
     "That cookies.txt file could not be read. Export it again with the 'Get cookies.txt "
     "LOCALLY' browser extension (Netscape format)."),
    (r"getaddrinfo failed|failed to resolve|name or service not known|network is unreachable|"
     r"winerror 100(51|54|60|61|65)|connection aborted|connectionerror|max retries exceeded|"
     r"could not resolve host|timed out",
     "There was no answer from the internet. Check your connection and try again."),
    (r"no space left|errno 28|winerror 112", "The disk is full. Free up some space and try again."),
    (r"\[instagram.*(no video|there is no video)|no video formats found.*instagram",
     "This Instagram post contains only photos, so there is no video to download."),
    (r"\[instagram.*(login|log in|logged|cookies|rate.?limit|empty media|not available|"
     r"unable to extract|restricted|http error 40[0-9])",
     "Instagram refused to show this post without a login. Choose a login method under "
     "'Instagram login' with an account that can see the post. If you already did, the saved "
     "login has probably expired: log in again in the browser, or export a new cookies.txt."),
    (r"not a bot", "YouTube is asking for proof that you are not a bot. Wait a while (turn off any "
     "VPN), press 'Check for updates', then try again."),
    (r"private video|video is private", "This video is private."),
    (r"members.only|join this channel", "This video is for paying channel members only."),
    (r"confirm your age|age.restricted", "This video is age-restricted and needs a YouTube login, "
     "which this tool does not use."),
    (r"live event will begin|premieres in", "This video has not been broadcast yet."),
    (r"video (is )?unavailable|has been removed|no longer available|not available in your country",
     "This video is unavailable (removed, or blocked in your country)."),
    (r"playlist does not exist|playlist.*(private|unviewable)", "This playlist is private or does not exist."),
    (r"drm", "This item is copy-protected (DRM) and cannot be downloaded."),
    (r"lookuperror|no results found", "No matching audio was found on YouTube for this track."),
    (r"spotifyexception|couldn.t get metadata|invalid (base62|id)|non existing id",
     "Spotify did not return this item's details. Check that the link is public and correct."),
    (r"ffmpeg.*(not found|not installed)|ffprobe.*not found",
     "ffmpeg is missing. Press 'Check for updates' to reinstall it."),
    (r"http error 403|unable to extract|nsig|signature|challenge|requested format is not available|"
     r"http error 429|audioprovidererror|yt-dlp download error", UPDATE_HINT),
]


def explain_error(lines, default):
    """Choose a plain-English explanation from a tool's output lines."""
    important = [l for l in lines if re.search(r"error|exception|failed|unable|denied", l, re.I)]
    for group in (important, lines[-15:]):
        text = "\n".join(group).lower()
        for pattern, message in ERROR_PATTERNS:
            if re.search(pattern, text):
                return message
    detail = important[-1].strip() if important else ""
    return default + (" Details: " + detail[:300] if detail else "")


# =============================================================================
# 5. BACKGROUND WORK WITHOUT FREEZING
# =============================================================================
# Jobs are generators. "yield WAIT" means "nothing to do until the next timer
# tick"; a plain "yield" means "refresh the window if needed, then carry on".

WAIT = object()


class Process:
    """A helper program whose output goes to a file that is read bit by bit."""

    def __init__(self, args, work_dir, stdout_file=None):
        env = dict(os.environ)
        # Lets yt-dlp and spotDL find deno.exe and ffmpeg.exe.
        env["PATH"] = TOOLS_DIR + os.pathsep + env.get("PATH", "")
        # COLUMNS stops spotDL from breaking its messages into short lines.
        env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONUNBUFFERED="1", COLUMNS="1000")
        # Resolve's own Python settings must not leak into the tools.
        for name in ("PYTHONHOME", "PYTHONPATH"):
            env.pop(name, None)
        handle, self.log_path = tempfile.mkstemp(prefix="out_", suffix=".log", dir=work_dir)
        out = open(stdout_file, "wb") if stdout_file else None
        file_log("RUN " + subprocess.list2cmdline(args))
        try:
            self.popen = subprocess.Popen(
                args, stdin=subprocess.DEVNULL, stdout=out or handle,
                stderr=handle if out else subprocess.STDOUT, cwd=work_dir, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as error:
            raise UserError("%s could not be started (%s). Press 'Check for updates'. If it happens "
                            "again, your antivirus may be blocking it."
                            % (os.path.basename(args[0]), error))
        finally:
            os.close(handle)
            if out:
                out.close()
        self.reader = open(self.log_path, "rb")
        self.rest = b""

    def new_lines(self, final=False):
        data = self.rest + self.reader.read()
        pieces = re.split(rb"[\r\n]+", data)
        self.rest = b"" if final else pieces.pop()
        return [p.decode("utf-8", "replace") for p in pieces if p.strip()]

    def kill(self):
        """Stop the program and everything it started (yt-dlp runs ffmpeg and deno)."""
        if self.popen.poll() is None:
            subprocess.call(["taskkill", "/F", "/T", "/PID", str(self.popen.pid)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                self.popen.wait(5)
            except subprocess.TimeoutExpired:
                pass


def run_process(args, work_dir, on_line=None, on_tick=None, stdout_file=None):
    """
    Run a program without blocking. Use as:  code, lines = yield from run_process(...)
    on_line(text) may return True to keep a line out of the results (progress lines).
    """
    process = Process(args, work_dir, stdout_file)
    lines = []
    try:
        while True:
            finished = process.popen.poll() is not None
            for line in process.new_lines(final=finished):
                if not (on_line and on_line(line)):
                    lines.append(line)
                    del lines[:-400]
            if on_tick:
                on_tick()
            if finished:
                break
            yield WAIT
    finally:
        process.kill()
        process.reader.close()
        try:
            os.remove(process.log_path)
        except OSError:
            pass
    file_log("EXIT %s  %s\n%s" % (process.popen.returncode, os.path.basename(args[0]),
                                  "\n".join("    " + l for l in lines[-60:])))
    return process.popen.returncode, lines


# =============================================================================
# 6. INSTALLING AND UPDATING THE HELPER TOOLS
# =============================================================================

def missing_tools(names=None):
    return [name for name in (names or TOOLS)
            if not all(os.path.isfile(os.path.join(TOOLS_DIR, f)) for f in TOOLS[name]["files"])]


def curl_problem(code, lines, what):
    text = " ".join(lines)
    if code in (5, 6, 7, 28):
        return "Could not reach the internet to download %s. Check your connection and try again." % what
    if re.search(r"error: (403|429)", text):
        return ("GitHub is limiting requests from your network, so %s could not be checked. "
                "Wait an hour and try again." % what)
    if code in (35, 60, 77):
        return ("A secure connection for %s could not be made. Check the date and time of your PC "
                "and any antivirus or company firewall." % what)
    if code == 23:
        return "Could not write %s to the disk. Check the free space on drive C:." % what
    return "Downloading %s failed (curl error %s). %s" % (what, code, text[:200])


def fetch_release(ui, name, work_dir):
    """Ask GitHub for the latest official release of a tool."""
    target = os.path.join(work_dir, "release.json")
    code, lines = yield from run_process(
        [CURL, "-fsSL", "--proto", "=https", "--retry", "2", "--connect-timeout", "15", "-o", target,
         "https://api.github.com/repos/%s/releases/latest" % TOOLS[name]["repo"]], work_dir)
    if code != 0:
        raise UserError(curl_problem(code, lines, name))
    release = read_json(target, {})
    for asset in release.get("assets", []):
        if re.match(TOOLS[name]["asset"], asset.get("name", "")):
            url = asset.get("browser_download_url", "")
            # Only ever download from the project's own GitHub release page.
            if not url.startswith("https://github.com/%s/releases/download/" % TOOLS[name]["repo"]):
                break
            return {"version": str(release.get("tag_name", "?")), "url": url, "name": asset["name"],
                    "size": int(asset.get("size") or 0), "digest": asset.get("digest") or ""}
    raise UserError("The official %s release page has no Windows download at the moment. "
                    "Try again later." % name)


def install_tool(ui, name, release, work_dir):
    """Download, verify and put one tool in place."""
    target = os.path.join(work_dir, release["name"])
    label = "%s %s" % (name, release["version"])

    def show_progress():
        done = os.path.getsize(target) if os.path.exists(target) else 0
        if release["size"]:
            ui.progress(done / release["size"], "Downloading %s: %s of %s" % (
                label, format_size(done), format_size(release["size"])))

    ui.log("Downloading %s (%s)..." % (label, format_size(release["size"])))
    code, lines = yield from run_process(
        [CURL, "-fsSL", "--proto", "=https", "--retry", "3", "--connect-timeout", "15",
         "-o", target, release["url"]], work_dir, on_tick=show_progress)
    if code != 0:
        raise UserError(curl_problem(code, lines, name))

    # Compare with the checksum GitHub publishes for the file.
    ui.progress(1, "Checking %s..." % name)
    digest = sha256()
    with open(target, "rb") as f:
        for block in iter(lambda: f.read(8388608), b""):
            digest.update(block)
            yield
    if release["digest"].startswith("sha256:") and release["digest"][7:].lower() != digest.hexdigest():
        raise UserError("The download of %s was damaged or changed on the way, so it was not "
                        "installed. Please try again." % name)

    ready = {}
    if target.lower().endswith(".zip"):
        ui.progress(1, "Unpacking %s..." % name)
        with zipfile.ZipFile(target) as archive:
            for wanted in TOOLS[name]["files"]:
                member = next((m for m in archive.namelist()
                               if m.split("/")[-1].lower() == wanted), None)
                if not member:
                    raise UserError("%s was not found inside the %s download." % (wanted, name))
                ready[wanted] = os.path.join(work_dir, wanted)
                with archive.open(member) as source, open(ready[wanted], "wb") as out:
                    for block in iter(lambda: source.read(8388608), b""):
                        out.write(block)
                        yield
    else:
        ready[TOOLS[name]["files"][0]] = target

    try:
        for filename, source in ready.items():
            os.replace(source, os.path.join(TOOLS_DIR, filename))
    except OSError as error:
        raise UserError("%s could not be saved in %s (%s). Close other copies of this window, check "
                        "your antivirus, and try again." % (name, TOOLS_DIR, error))
    manifest = read_json(MANIFEST_FILE, {})
    manifest[name] = {"version": release["version"], "digest": "sha256:" + digest.hexdigest(),
                      "installed": time.time()}
    write_json(MANIFEST_FILE, manifest)
    ui.log("%s is installed." % label, "good")


def tools_job(ui, names, update):
    """Install whatever is missing from names and, if update is set, update the rest."""
    if not os.path.isfile(CURL):
        raise UserError("Windows' own download program (curl.exe) is missing. This tool needs "
                        "Windows 10 version 1803 or newer.")
    os.makedirs(TOOLS_DIR, exist_ok=True)
    work_dir = tempfile.mkdtemp(prefix="_new_", dir=TOOLS_DIR)
    problems = []
    try:
        for name in names:
            absent = bool(missing_tools([name]))
            if not absent and not update:
                continue
            installed = read_json(MANIFEST_FILE, {}).get(name, {})
            age_days = (time.time() - installed.get("installed", 0)) / 86400.0
            if not absent and age_days < TOOLS[name].get("min_age_days", 0):
                ui.log("%s is recent enough (%d days old)." % (name, age_days))
                continue
            ui.progress(0, "Checking the latest %s..." % name)
            try:
                release = yield from fetch_release(ui, name, work_dir)
                if not absent and release["digest"] and release["digest"] == installed.get("digest"):
                    ui.log("%s is up to date (%s)." % (name, release["version"]))
                    continue
                yield from install_tool(ui, name, release, work_dir)
            except UserError as error:
                problems.append(name)
                ui.log(str(error), "bad")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    if problems:
        raise UserError("Not finished: %s. Press 'Check for updates' to try again." % ", ".join(problems))


# =============================================================================
# 7. DOWNLOADING AND CONVERTING
# =============================================================================

META, PROGRESS, AFTER = "RDD_META ", "RDD_PROGRESS ", "RDD_AFTER "


def login_args(settings, work_dir):
    """The yt-dlp options for the chosen Instagram login."""
    if settings["login_mode"] == "browser":
        return ["--cookies-from-browser", settings["browser"]]
    if settings["login_mode"] == "file":
        source = settings["cookie_file"]
        if not source or not os.path.isfile(source):
            raise UserError("Choose your cookies.txt file under 'Instagram login' first (or switch "
                            "to 'No login').")
        # yt-dlp writes to the cookie file it is given, so it gets a copy.
        copy = os.path.join(work_dir, "cookies.txt")
        shutil.copyfile(source, copy)
        return ["--cookies", copy]
    return []


def ytdlp_base(extra):
    return [YTDLP, "--ignore-config", "--no-colors", "--ffmpeg-location", TOOLS_DIR,
            "--js-runtimes", "deno:" + DENO, "--socket-timeout", "20"] + extra


def ytdlp_list(ui, url, extra, work_dir):
    """Read a playlist or carousel. Returns [{'title', 'args'}], one per item."""
    ui.progress(0, "Reading the list...")
    target = os.path.join(work_dir, "list.json")
    code, lines = yield from run_process(
        ytdlp_base(extra) + ["--yes-playlist", "--flat-playlist", "-J", "--", url],
        work_dir, stdout_file=target)
    data = read_json(target, {})
    if not data:
        raise UserError(explain_error(lines, "The list could not be read."))
    entries = data.get("entries")
    if entries is None:                             # a single video after all
        return [{"title": data.get("title") or "", "args": ["--no-playlist", "--", url]}]
    items = []
    for number, entry in enumerate(entries, 1):
        entry = entry or {}
        if entry.get("_type") in ("url", "url_transparent") and entry.get("url"):
            args = ["--no-playlist", "--", entry["url"]]
        else:                                       # carousel: select by position
            args = ["--yes-playlist", "--playlist-items", str(number), "--", url]
        items.append({"title": entry.get("title") or "", "args": args})
    if not items:
        raise UserError("There is nothing to download in this link (an empty list, or only photos).")
    return items


def ytdlp_download(ui, item, fmt, quality, extra, work_dir):
    """Download one item with yt-dlp. Returns (path, details)."""
    args = ytdlp_base(extra) + [
        "--newline", "--progress", "--progress-delta", "0.25", "--no-mtime",
        "--print", "before_dl:" + META + "%(.{id,title,uploader,height,width})j",
        "--progress-template", "download:" + PROGRESS +
        "%(progress.downloaded_bytes)s|%(progress.total_bytes)s|%(progress.total_bytes_estimate)s"
        "|%(progress.speed)s|%(info.vcodec)s",
        "--progress-template", "postprocess:" + AFTER + "%(progress.postprocessor)s",
        # A fixed name in a private folder; the real name is given afterwards.
        "-o", os.path.join(work_dir.replace("%", "%%"), "media.%(ext)s")]
    if fmt == "mp4":
        # Closest resolution first, then SDR and frame rate, then H.264/AAC when
        # it exists at that size, because that needs no conversion.
        resolution = "res:%d" % quality if quality else "res"
        args += ["-f", "bv*+ba/b", "-S", resolution + ",hdr:sdr,fps,vcodec:h264,acodec:aac",
                 "--merge-output-format", "mp4/mkv"]
    else:
        args += ["-f", "ba/b", "-x", "--audio-format", "mp3", "--audio-quality", "%dK" % quality,
                 "--embed-metadata"]
    details = {}

    def on_line(line):
        if line.startswith(META):
            try:
                details.update(json.loads(line[len(META):]))
            except ValueError:
                return False
            if details.get("title"):
                ui.log("Found: " + details["title"])
            return True
        if line.startswith(PROGRESS):
            values = (line[len(PROGRESS):].split("|") + [""] * 5)[:5]
            done, total, estimate, speed = [number_or_zero(v) for v in values[:4]]
            total = total or estimate
            part = min(done / total, 1.0) if total else 0.0
            is_audio = values[4] == "none"
            if fmt == "mp4":
                part = 0.85 + part * 0.1 if is_audio else part * 0.85
            else:
                part *= 0.9
            ui.progress(part, "Downloading %s%s%s" % (
                "audio" if is_audio or fmt == "mp3" else "video",
                " of " + format_size(total) if total else "",
                " at %s/s" % format_size(speed) if speed else ""))
            return True
        if line.startswith(AFTER):
            ui.progress(0.95, "Converting to MP3..." if fmt == "mp3" else "Joining video and audio...")
            return True
        return False

    ui.progress(0, "Contacting the site...")
    code, lines = yield from run_process(args + item["args"], work_dir, on_line)
    wanted = (".mp3",) if fmt == "mp3" else (".mp4", ".mkv", ".webm", ".mov")
    found = [os.path.join(work_dir, n) for n in os.listdir(work_dir)
             if re.match(r"^media\.\w+$", n) and n.lower().endswith(wanted)]
    if code != 0 or not found or os.path.getsize(found[0]) == 0:
        raise UserError(explain_error(lines, "The download failed."))
    return found[0], details


def number_or_zero(text):
    try:
        return float(text)
    except ValueError:
        return 0.0


def probe_media(path, work_dir):
    """Read codecs, duration and frame timing with ffprobe."""
    target = os.path.join(work_dir, "probe.json")
    code, lines = yield from run_process(
        [FFPROBE, "-v", "error", "-of", "json", "-show_entries",
         "format=duration,format_name:stream=codec_type,codec_name,pix_fmt,width,height,"
         "r_frame_rate,avg_frame_rate,color_transfer:stream_disposition=attached_pic", path],
        work_dir, stdout_file=target)
    data = read_json(target, {})
    streams = data.get("streams", [])
    info = {
        "duration": number_or_zero(data.get("format", {}).get("duration", "")),
        "container": data.get("format", {}).get("format_name", ""),
        "video": next((s for s in streams if s.get("codec_type") == "video"
                       and not s.get("disposition", {}).get("attached_pic")), None),
        "audio": next((s for s in streams if s.get("codec_type") == "audio"), None),
    }
    if code != 0 or not (info["video"] or info["audio"]):
        raise UserError("The downloaded file could not be read. Please try the download again.")

    if info["video"]:
        # The header's frame rate is not reliable, so look at the time of every frame.
        target = os.path.join(work_dir, "frames.csv")
        yield from run_process(
            [FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
             "-of", "csv=p=0", path], work_dir, stdout_file=target)
        with open(target, encoding="ascii", errors="ignore") as f:
            times = sorted(float(t) for t in re.findall(r"^-?\d+\.\d+", f.read(), re.M))
        info["fps"], info["variable"] = analyse_frame_times(times)
    return info


def analyse_frame_times(times):
    """
    Returns ((num, den), is_variable). The rate is the standard frame rate that
    fits best. A video counts as variable when over 1% of its frames are off-beat
    or its average speed drifts away from its usual speed.
    """
    gaps = [b - a for a, b in zip(times, times[1:])]
    if not gaps or times[-1] <= times[0]:
        return (30, 1), False
    usual = sorted(gaps)[len(gaps) // 2] or (times[-1] - times[0]) / len(gaps)
    average = (times[-1] - times[0]) / len(gaps)
    off_beat = sum(1 for g in gaps if abs(g - usual) > max(usual * 0.1, 0.0015))
    variable = off_beat > len(gaps) * 0.01 or abs(average - usual) > usual * 0.01
    # For steady video the average is more exact than any one (rounded) gap.
    rate = 1.0 / (usual if variable else average)
    best = min(STANDARD_FPS, key=lambda r: abs(float(r[0]) / r[1] - rate))
    return best, variable


def conversion_plan(info):
    """Decide whether Resolve needs a converted copy. Returns (video, audio, reasons)."""
    video, audio = info["video"], info["audio"]
    reasons = []
    if video["codec_name"] != "h264":
        reasons.append("it is %s video" % video["codec_name"].upper())
    elif video.get("pix_fmt") not in ("yuv420p", "yuvj420p"):
        reasons.append("its colour format is unusual")
    if info["variable"]:
        reasons.append("its frame rate varies")
    convert_video = bool(reasons)
    convert_audio = bool(audio) and audio["codec_name"] != "aac"
    if convert_audio:
        reasons.append("its sound is %s" % audio["codec_name"].upper())
    if "mp4" not in info["container"]:
        reasons.append("it is not an MP4 file")
    return convert_video, convert_audio, reasons


def make_resolve_friendly(ui, path, info, work_dir):
    """Convert to H.264/AAC MP4 with a constant frame rate, only where needed."""
    convert_video, convert_audio, reasons = conversion_plan(info)
    if not reasons:
        return path
    if convert_video:
        ui.log("Converting for Resolve because %s. This can take a while for long or 4K videos."
               % " and ".join(reasons))
    else:
        ui.log("Adjusting the file because %s (quick)." % " and ".join(reasons))
    if (info["video"].get("color_transfer") or "") in ("smpte2084", "arib-std-b67") and convert_video:
        ui.log("This is an HDR video; its colours may look flat after conversion.", "warn")

    output = os.path.join(work_dir, "converted.mp4")
    args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", path,
            "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]
    if convert_video:
        args += ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264", "-preset", "veryfast",
                 "-crf", "17", "-pix_fmt", "yuv420p", "-fps_mode", "cfr", "-r", "%d/%d" % info["fps"]]
    else:
        args += ["-c:v", "copy"]
    args += ["-c:a", "aac", "-b:a", "256k", "-ar", "48000"] if convert_audio else ["-c:a", "copy"]
    args += ["-movflags", "+faststart", "-progress", "pipe:1", "-nostats", output]

    def on_line(line):
        match = re.match(r"^(\w+)=\s*(.*)$", line)
        if match and match.group(1) == "out_time_us" and info["duration"]:
            part = min(max(number_or_zero(match.group(2)) / 1e6 / info["duration"], 0), 1)
            ui.progress(part, "Converting to H.264 for Resolve")
        return bool(match)

    ui.progress(0, "Converting to H.264 for Resolve")
    code, lines = yield from run_process(args, work_dir, on_line)
    if code != 0 or not os.path.exists(output) or os.path.getsize(output) == 0:
        raise UserError(explain_error(lines, "The conversion to H.264 failed."))
    return output


def spotify_list(ui, url, work_dir):
    """Read the details of a track, album or playlist. Returns a list of songs."""
    ui.progress(0, "Reading the details from Spotify...")
    target = os.path.join(work_dir, "songs.spotdl")
    code, lines = yield from run_process(
        [SPOTDL, "save", url, "--save-file", target, "--ffmpeg", FFMPEG, "--log-level", "INFO"], work_dir)
    songs = [s for s in read_json(target, []) if isinstance(s, dict) and s.get("name")]
    if not songs:
        raise UserError(explain_error(lines, "Spotify's details could not be read. " + UPDATE_HINT))
    return songs


def spotify_batch(ui, songs, number, total, bitrate, batch_dir):
    """
    Let spotDL download up to SPOTIFY_BATCH songs at the same time, each saved as
    <song id>.mp3 with tags and cover art. Returns spotDL's output lines.
    """
    # Giving spotDL the saved details avoids asking Spotify for them again.
    song_file = os.path.join(batch_dir, "batch.spotdl")
    write_json(song_file, songs)
    if total > 1:
        text = "Finding and downloading tracks %d-%d of %d..." % (number, number + len(songs) - 1, total)
    else:
        text = "Finding and downloading the matching audio (takes about a minute)..."

    def count_finished():
        done = sum(1 for n in os.listdir(batch_dir) if n.endswith(".mp3"))
        ui.progress(0.1 + 0.7 * done / len(songs), text)

    code, lines = yield from run_process(
        [SPOTDL, "download", song_file, "--format", "mp3", "--bitrate", "%dk" % bitrate,
         "--ffmpeg", FFMPEG, "--threads", str(len(songs)), "--print-errors", "--log-level", "INFO",
         "--audio", "youtube-music", "youtube", "--lyrics",      # no lyrics providers: faster
         "--output", os.path.join(batch_dir, "{track-id}.{output-ext}")],
        batch_dir, on_tick=count_finished)
    return lines


def spotify_result(ui, song, lines, bitrate, batch_dir, work_dir):
    """
    Get one song out of a finished batch. spotDL reports success even when a song
    fails, so only the file counts. spotDL contains its own, older yt-dlp; when that
    fails on a match it did find, the up-to-date yt-dlp downloads the same match.
    """
    path = os.path.join(batch_dir, "%s.mp3" % song.get("song_id"))
    if os.path.isfile(path) and os.path.getsize(path) > 0:
        copy = os.path.join(work_dir, "media.mp3")
        shutil.copyfile(path, copy)                 # a playlist can contain a song twice
        return copy
    own_lines = [l for l in lines if str(song.get("song_id")) in l]
    match = re.search(r"https://(?:www|music)\.youtube\.com/watch\?v=[\w-]{11}", "\n".join(own_lines))
    if not match:
        raise UserError(explain_error(own_lines or lines, "spotDL could not download this track."))
    ui.log("spotDL found the track but could not download it; using yt-dlp for the same match.")
    path, _ = yield from ytdlp_download(
        ui, {"args": ["--no-playlist", "--", match.group(0)]}, "mp3", bitrate, [], work_dir)
    path = yield from tag_song(path, song, work_dir)
    return path


def tag_song(path, song, work_dir):
    """Write title, artist, album and cover art into an MP3 with ffmpeg."""
    cover = os.path.join(work_dir, "cover.jpg")
    cover_url = str(song.get("cover_url") or "")
    if cover_url.startswith("https://"):
        yield from run_process([CURL, "-fsSL", "--proto", "=https", "--max-time", "30", "-o", cover,
                                cover_url], work_dir)
    has_cover = os.path.exists(cover) and os.path.getsize(cover) > 0
    output = os.path.join(work_dir, "tagged.mp3")
    args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", path]
    args += ["-i", cover, "-map", "0:a", "-map", "1:0", "-disposition:v", "attached_pic"] if has_cover \
        else ["-map", "0:a"]
    tags = {"title": song.get("name"), "artist": "/".join(song.get("artists") or [song.get("artist") or ""]),
            "album": song.get("album_name"), "album_artist": song.get("album_artist"),
            "track": song.get("track_number"), "date": song.get("year")}
    args += ["-c", "copy", "-map_metadata", "-1", "-id3v2_version", "3"]
    for key, value in tags.items():
        if value:
            args += ["-metadata", "%s=%s" % (key, value)]
    code, lines = yield from run_process(args + [output], work_dir)
    if code != 0 or not os.path.exists(output):
        file_log("Tagging failed; keeping the untagged file")
        return path
    return output


# =============================================================================
# 8. RESOLVE: IMPORTING AND TIMELINE PLACEMENT
# =============================================================================
# Every call below is documented in Resolve's Developer\Scripting\README.txt.

def timecode_to_frames(timecode, fps):
    """Convert HH:MM:SS:FF to a frame number. A ';' marks drop-frame timecode."""
    match = re.match(r"^(\d+)[:;](\d+)[:;](\d+)([:;.])(\d+)$", timecode or "")
    if not match:
        raise ValueError("unexpected timecode %r" % (timecode,))
    hours, minutes, seconds, frames = [int(match.group(i)) for i in (1, 2, 3, 5)]
    base = int(round(fps))
    total = (hours * 3600 + minutes * 60 + seconds) * base + frames
    if ";" in timecode:
        # Drop-frame skips 2 numbers (4 at 59.94) each minute except every tenth.
        all_minutes = hours * 60 + minutes
        total -= int(round(base / 15.0)) * (all_minutes - all_minutes // 10)
    return total


def exact_fps(value):
    """Resolve reports 23.976 / 29.97 / 59.94; return the exact rate."""
    fps = float(str(value).split()[0])
    nearest = round(fps)
    return nearest * 1000.0 / 1001.0 if 0 < abs(nearest - fps) < 0.1 else fps


def find_overlap(ranges, start, end):
    """The first (start, end) range that touches [start, end), or None."""
    return next((r for r in ranges if r[0] < end and r[1] > start), None)


def choose_position(playhead, length, target_ranges, all_ranges, timeline_start):
    """
    The placement rule. Returns (start_frame, rule), where rule is "playhead" or "end".
    target_ranges: clips on the tracks that will be used
    all_ranges:    clips on every track (to find the end of the timeline)
    """
    if playhead is not None and not find_overlap(target_ranges, playhead, playhead + length):
        return playhead, "playhead"
    return max([r[1] for r in all_ranges] + [timeline_start]), "end"


class ResolveBridge:
    """Everything that talks to the open project."""

    PLAYHEAD_PAGES = ("cut", "edit", "color", "fairlight", "deliver")

    def __init__(self, resolve_app):
        self.resolve = resolve_app

    def project(self):
        manager = self.resolve.GetProjectManager() if self.resolve else None
        project = manager.GetCurrentProject() if manager else None
        if not project:
            raise UserError("No project is open in Resolve. Open a project, then try again.")
        return project

    def project_media_folder(self, ignore):
        """
        'Downloads' next to the project's media, or None if there is no media yet.
        ignore: shared folders (the music and SFX libraries) that say nothing about
        where this project lives.
        """
        ignore = [os.path.normcase(os.path.abspath(f)) for f in ignore if f]
        try:
            pool = self.project().GetMediaPool()
            folders, queue, checked = Counter(), [pool.GetRootFolder()], 0
            while queue and checked < 150:          # enough to know, still quick
                folder = queue.pop(0)
                queue.extend(folder.GetSubFolderList() or [])
                for clip in (folder.GetClipList() or [])[:50]:
                    path = clip.GetClipProperty("File Path")
                    checked += 1
                    folder_path = os.path.dirname(path) if path else ""
                    if os.path.isabs(folder_path) and os.path.isdir(folder_path) and not any(
                            (os.path.normcase(folder_path) + os.sep).startswith(i.rstrip(os.sep) + os.sep)
                            for i in ignore):
                        folders[folder_path] += 1
            if folders:
                best = folders.most_common(1)[0][0]
                return best if os.path.basename(best) == "Downloads" else os.path.join(best, "Downloads")
        except (UserError, AttributeError, TypeError):
            pass
        return None

    def import_file(self, path, project_id):
        """Import into the 'Downloads' bin. Returns the new MediaPoolItem."""
        project = self.project()
        if project.GetUniqueId() != project_id:
            raise UserError("A different project was opened during the download, so nothing was "
                            "imported. The file is saved here: " + path)
        pool = project.GetMediaPool()
        root = pool.GetRootFolder() if pool else None
        if not root:
            raise UserError("Resolve did not give access to the Media Pool. The file is saved here: " + path)
        target = next((f for f in root.GetSubFolderList() or [] if f.GetName() == BIN_NAME), None)
        if not target:
            target = pool.AddSubFolder(root, BIN_NAME)
            if not target:
                raise UserError("Resolve could not create the '%s' bin. The file is saved here: %s"
                                % (BIN_NAME, path))
        previous = pool.GetCurrentFolder()
        if not pool.SetCurrentFolder(target):
            raise UserError("Resolve could not open the '%s' bin. The file is saved here: %s"
                            % (BIN_NAME, path))
        imported = pool.ImportMedia([path])
        if previous:
            pool.SetCurrentFolder(previous)
        if not imported or not imported[0]:
            raise UserError("Resolve refused to import the file. Try dragging it into the Media Pool "
                            "yourself: " + path)
        return imported[0]

    def track_ranges(self, timeline, kind, index):
        return [(item.GetStart(), item.GetEnd())
                for item in timeline.GetItemListInTrack(kind, index) or [] if item]

    def playhead_frame(self, timeline, fps, ui):
        """The playhead as a timeline frame, or None if Resolve will not tell."""
        if self.resolve.GetCurrentPage() not in self.PLAYHEAD_PAGES:
            # Resolve only reports the playhead on these pages.
            ui.log("Switching to the Edit page to read the playhead.")
            self.resolve.OpenPage("edit")
            time.sleep(0.5)
        try:
            return timeline.GetStartFrame() + (timecode_to_frames(timeline.GetCurrentTimecode(), fps) -
                                               timecode_to_frames(timeline.GetStartTimecode(), fps))
        except (ValueError, TypeError) as error:
            file_log("Playhead not readable: %s" % error)
            return None

    def clip_length(self, clip, fps):
        """
        Upper estimate of a clip's length in timeline frames. It can be one frame
        too long, never too short, so nothing existing is ever touched.
        """
        item, duration = clip["item"], clip["duration"]
        if clip["fmt"] == "mp4":
            frames = number_or_zero(item.GetClipProperty("Frames"))
            clip_fps = number_or_zero(item.GetClipProperty("FPS"))
            if frames and clip_fps:
                return max(1, math.ceil(frames / exact_fps(clip_fps) * fps - 0.1))
        return max(1, math.ceil((duration + 0.03) * fps))

    def place(self, clips, project_id, ui):
        """
        Put clips on the timeline one after another.
        clips: [{"item": MediaPoolItem, "duration": seconds, "fmt": "mp4"|"mp3", "title": text}]
        Returns the number of clips confirmed on the timeline.
        """
        project = self.project()
        if project.GetUniqueId() != project_id:
            raise UserError("A different project was opened during the download, so the timeline was "
                            "left alone. The files are in the first project's '%s' bin." % BIN_NAME)
        timeline = project.GetCurrentTimeline()
        if not timeline:
            ui.log("This project has no open timeline, so the files were only added to the Media Pool "
                   "(bin '%s')." % BIN_NAME, "warn")
            return 0

        is_video = clips[0]["fmt"] == "mp4"
        tracks = [("video", 1), ("audio", 1)] if is_video else [("audio", 1)]
        if timeline.GetTrackCount("audio") < 1 and not timeline.AddTrack("audio", "stereo"):
            raise UserError("The timeline has no audio track and Resolve could not add one. "
                            "The files are in the '%s' bin." % BIN_NAME)
        # Resolve reports success for locked tracks too, so check that first.
        for kind, index in tracks:
            if timeline.GetIsTrackLocked(kind, index):
                raise UserError("%s track %d is locked, so nothing was placed. Unlock it and drag the "
                                "files in from the '%s' bin." % (kind.capitalize(), index, BIN_NAME))

        fps = exact_fps(timeline.GetSetting("timelineFrameRate"))
        all_ranges = []
        for kind in ("video", "audio", "subtitle"):
            for index in range(1, (timeline.GetTrackCount(kind) or 0) + 1):
                all_ranges += self.track_ranges(timeline, kind, index)
        target_ranges = [r for kind, index in tracks for r in self.track_ranges(timeline, kind, index)]
        playhead = self.playhead_frame(timeline, fps, ui)
        length = sum(self.clip_length(clip, fps) for clip in clips)
        position, rule = choose_position(playhead, length, target_ranges, all_ranges,
                                         timeline.GetStartFrame())
        if rule == "playhead":
            ui.log("Placement rule: AT THE PLAYHEAD (nothing is in the way on the target tracks).")
        elif playhead is None:
            ui.log("Placement rule: AFTER THE LAST CLIP (Resolve did not report the playhead).")
        else:
            ui.log("Placement rule: AFTER THE LAST CLIP (at the playhead it would overlap an existing clip).")

        pool = project.GetMediaPool()
        placed = 0
        for clip in clips:
            info = {"mediaPoolItem": clip["item"], "trackIndex": 1, "recordFrame": position}
            if not is_video:
                info["mediaType"] = 2               # audio only
            result = pool.AppendToTimeline([info])
            # Do not trust the return value alone: look for the clip on the track.
            found = None
            if result and result[0]:
                wanted = result[0].GetUniqueId()
                found = next((i for i in timeline.GetItemListInTrack(*tracks[0]) or []
                              if i and i.GetUniqueId() == wanted), None)
            if not found:
                ui.log("Resolve did not add '%s' to the timeline. Drag it in from the '%s' bin."
                       % (clip["title"], BIN_NAME), "bad")
                continue
            if found.GetStart() != position or found.GetDuration() < self.clip_length(clip, fps) - 3:
                ui.log("'%s' was added, but Resolve moved or shortened it. Please check it on the "
                       "timeline." % clip["title"], "warn")
            placed += 1
            position = found.GetEnd()
        return placed


# =============================================================================
# 9. THE COMPLETE DOWNLOAD JOB
# =============================================================================

def prepare_folder(ui, chosen, use_fallback):
    """Create the download folder and make sure that it can be written to."""
    for folder in (chosen, fallback_folder()) if use_fallback else (chosen,):
        try:
            os.makedirs(folder, exist_ok=True)
            handle, probe = tempfile.mkstemp(dir=folder)
            os.close(handle)
            os.remove(probe)
            return os.path.abspath(folder)
        except (OSError, ValueError) as error:
            ui.log("Cannot save in %s (%s)." % (folder, error), "warn")
    raise UserError("Nothing was downloaded, because the files could not be saved. Choose another "
                    "folder under 'Save to'.")


def download_job(ui, bridge, link, whole_list, settings, folder):
    """Download, convert, import and place everything behind one link."""
    fmt = "mp3" if link["platform"] == "Spotify" else settings["format"]
    quality = dict(QUALITY[fmt])[settings["quality_" + fmt]]
    project_id = bridge.project().GetUniqueId()     # stops here if no project is open

    needed = ["yt-dlp", "Deno", "ffmpeg"] if link["platform"] != "Spotify" else ["spotDL", "yt-dlp", "Deno", "ffmpeg"]
    if missing_tools(needed):
        yield from tools_job(ui, needed, update=False)

    prefix = {key: text for key, _, text in DESTINATIONS}[settings["destination"]]
    # Library files must not quietly end up somewhere else, so only project files
    # may use the fallback folder.
    folder = prepare_folder(ui, folder, use_fallback=settings["destination"] == "project")
    work_root = tempfile.mkdtemp(prefix="_incomplete_", dir=folder)
    finished, failures = [], []
    batch_dir, batch_lines = work_root, []          # only used for Spotify
    try:
        ui.progress(0, "Checking the internet connection...")
        site = {"YouTube": "www.youtube.com", "Spotify": "open.spotify.com",
                "Instagram": "www.instagram.com"}[link["platform"]]
        code, lines = yield from run_process(
            [CURL, "-sS", "-o", "NUL", "--connect-timeout", "10", "--max-time", "20", "https://" + site],
            work_root)
        if code in (5, 6, 7, 28):
            raise UserError("No internet connection, or %s cannot be reached. Nothing was downloaded." % site)

        # --- What is there to download?
        extra = login_args(settings, work_root) if link["platform"] == "Instagram" else []
        if link["platform"] == "Spotify":
            items = yield from spotify_list(ui, link["url"], work_root)
            if not whole_list:
                items = items[:1]
        elif whole_list:
            items = yield from ytdlp_list(ui, link["url"], extra, work_root)
        elif link["multi"]:
            items = [{"title": "", "args": (["--yes-playlist", "--playlist-items", "1"]
                      if link["only_list"] or link["platform"] == "Instagram" else ["--no-playlist"])
                      + ["--", link["url"]]}]
        else:
            items = [{"title": "", "args": ["--no-playlist", "--", link["url"]]}]
        total = len(items)
        if link["only_list"] and not whole_list:
            ui.log("Only the first item is downloaded because 'Download whole playlist/album' is off.", "warn")
        if total > 1:
            ui.log("%d items to download." % total)

        # --- Download the items one by one; one failure does not stop the rest.
        for number, item in enumerate(items, 1):
            ui.set_item(number, total)
            work_dir = tempfile.mkdtemp(prefix="item_", dir=work_root)
            title = item.get("title") or item.get("name") or ""
            try:
                if link["platform"] == "Spotify":
                    artists = item.get("artists") or [item.get("artist") or ""]
                    title = "%s - %s" % (", ".join(a for a in artists[:3] if a), item["name"])
                    ui.log("%s%s" % ("Item %d of %d: " % (number, total) if total > 1 else "", title))
                    if (number - 1) % SPOTIFY_BATCH == 0:
                        batch_dir = tempfile.mkdtemp(prefix="batch_", dir=work_root)
                        batch_lines = yield from spotify_batch(
                            ui, items[number - 1:number - 1 + SPOTIFY_BATCH], number, total, quality, batch_dir)
                    path = yield from spotify_result(ui, item, batch_lines, quality, batch_dir, work_dir)
                else:
                    if total > 1:
                        ui.log("Item %d of %d" % (number, total))
                    path, details = yield from ytdlp_download(ui, item, fmt, quality, extra, work_dir)
                    title = details.get("title") or title or "download"
                    if link["platform"] == "Instagram" and details.get("id"):
                        title += " " + details["id"]    # titles are all "Video by ..."

                info = yield from probe_media(path, work_dir)
                if fmt == "mp4":
                    if not info["video"]:
                        raise UserError("This item has no video, only sound. Choose MP3 for it.")
                    got = min(info["video"]["width"], info["video"]["height"])
                    if quality and got < quality * 0.9:
                        ui.log("%dp is not available for this video; %dp is the best there is." % (quality, got))
                    converted = yield from make_resolve_friendly(ui, path, info, work_dir)
                    if converted != path:
                        path = converted
                        info = yield from probe_media(path, work_dir)

                name = "%0*d - %s" % (max(2, len(str(total))), number, title) if total > 1 else title
                final = unique_path(folder, prefix + safe_filename(name), "." + fmt)
                os.replace(path, final)
                ui.log("Saved: " + final)

                ui.progress(1, "Importing into Resolve...")
                yield
                clip = bridge.import_file(final, project_id)
                finished.append({"item": clip, "duration": info["duration"], "fmt": fmt, "title": title})
            except UserError as error:
                failures.append((number, title, str(error)))
                ui.log(("Item %d failed: " % number if total > 1 else "") + str(error), "bad")
                file_log("ITEM FAILED %s" % error)
            except OSError as error:
                failures.append((number, title, str(error)))
                ui.log("Windows reported a file problem: %s" % error, "bad")
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)
            yield

        # --- Put everything that worked on the timeline in one go.
        placed = 0
        if finished:
            ui.progress(1, "Placing on the timeline...")
            yield
            placed = bridge.place(finished, project_id, ui)
    except Cancelled:
        if finished:
            ui.log("%d finished file(s) are in the '%s' bin. They were not put on the timeline."
                   % (len(finished), BIN_NAME), "warn")
        raise
    finally:
        shutil.rmtree(work_root, ignore_errors=True)

    # --- Summary
    if failures and total > 1:
        ui.log("%d of %d items failed:" % (len(failures), total), "bad")
        for number, title, reason in failures:
            ui.log("  %d. %s - %s" % (number, title or "unknown title", reason.split("\n")[0]), "bad")
    if not finished:
        return "Failed: nothing was imported. See the log for the reason."
    summary = "%d of %d imported, %d placed on the timeline." % (len(finished), total, placed)
    ui.log("Done. " + summary, "warn" if failures or placed < len(finished) else "good")
    return "Done: " + summary


# =============================================================================
# 10. THE POPUP WINDOW
# =============================================================================

COLOURS = {"good": "#6fcf7f", "bad": "#ff7b72", "warn": "#e8b75a", "": "#d0d0d0"}


class DownloaderWindow:
    def __init__(self, fusion_app, bmd_module, resolve_app):
        self.fusion = fusion_app
        self.ui = fusion_app.UIManager
        self.dispatcher = bmd_module.UIDispatcher(self.ui)
        self.bridge = ResolveBridge(resolve_app)
        self.settings = load_settings()
        self.link = classify_url("")
        self.job = None
        self.item, self.total = 1, 1
        self.last_progress = None
        self.shown_format = None            # which quality list is on screen
        self.auto_folder = ""               # the automatic folder of the current project
        self.folder_project = ""            # the project that the folder on screen belongs to
        self.build()

    # ----- Layout ------------------------------------------------------------
    def build(self):
        ui = self.ui

        def label(text, width=110):
            return ui.Label({"Text": text, "Weight": 0, "MinimumSize": [width, 24]})

        def row(*children):
            return ui.HGroup({"Weight": 0, "Spacing": 6}, list(children))

        self.window = self.dispatcher.AddWindow(
            {"ID": WINDOW_ID, "WindowTitle": APP_NAME, "Geometry": [300, 130, 680, 740]},
            ui.VGroup({"Spacing": 8}, [
                row(label("Link"),
                    ui.LineEdit({"ID": "Url", "PlaceholderText": "Paste a YouTube, Spotify or Instagram link",
                                 "ClearButtonEnabled": True, "Weight": 1}),
                    ui.Button({"ID": "Paste", "Text": "Paste", "Weight": 0})),
                row(label("Platform"), ui.Label({"ID": "Platform", "Text": "-", "Weight": 1})),
                ui.Label({"ID": "Note", "Text": "", "WordWrap": True, "Weight": 0, "MinimumSize": [100, 34]}),
                row(label("Format"), ui.ComboBox({"ID": "Format", "Weight": 1}),
                    label("Quality", 60), ui.ComboBox({"ID": "Quality", "Weight": 1})),
                row(label(""), ui.CheckBox({"ID": "Whole", "Text": "Download whole playlist/album",
                                            "Enabled": False, "Weight": 1})),
                row(label("Destination"), ui.ComboBox({"ID": "Destination", "Weight": 1})),
                row(label("Save to"),
                    ui.LineEdit({"ID": "Folder", "Weight": 1,
                                 "PlaceholderText": "Click Browse to choose this folder (asked only once)"}),
                    ui.Button({"ID": "FolderBrowse", "Text": "Browse...", "Weight": 0}),
                    ui.Button({"ID": "FolderAuto", "Text": "Automatic", "Weight": 0,
                               "ToolTip": "A 'Downloads' folder next to this project's media"})),
                row(label("Instagram login"), ui.ComboBox({"ID": "LoginMode", "Weight": 1}),
                    ui.ComboBox({"ID": "Browser", "Weight": 1})),
                row(label(""),
                    ui.LineEdit({"ID": "CookieFile", "ReadOnly": True, "Weight": 1,
                                 "PlaceholderText": "No cookies.txt file chosen"}),
                    ui.Button({"ID": "CookieBrowse", "Text": "Choose file...", "Weight": 0})),
                row(ui.Button({"ID": "Download", "Text": "Download", "Weight": 2, "MinimumSize": [100, 32]}),
                    ui.Button({"ID": "Cancel", "Text": "Cancel", "Enabled": False, "Weight": 1,
                               "MinimumSize": [80, 32]}),
                    ui.Button({"ID": "Update", "Text": "Check for updates", "Weight": 1,
                               "MinimumSize": [120, 32]})),
                ui.Label({"ID": "Status", "Text": "Ready.", "Weight": 0}),
                ui.Label({"ID": "Bar", "Text": "", "Weight": 0, "MinimumSize": [100, 20],
                          "MaximumSize": [10000, 20], "Alignment": {"AlignHCenter": True, "AlignVCenter": True}}),
                ui.TextEdit({"ID": "Log", "ReadOnly": True, "Weight": 1}),
            ]))
        self.items = self.window.GetItems()
        self.timer = ui.Timer({"ID": "JobTimer", "Interval": 150})

        self.items["Format"].AddItems(FORMATS)
        self.items["Format"].CurrentIndex = 1 if self.settings["format"] == "mp3" else 0
        self.items["LoginMode"].AddItems([text for _, text in LOGIN_MODES])
        self.items["LoginMode"].CurrentIndex = [k for k, _ in LOGIN_MODES].index(
            self.settings["login_mode"]) if self.settings["login_mode"] in dict(LOGIN_MODES) else 0
        self.items["Browser"].AddItems(BROWSERS)
        self.items["Browser"].CurrentIndex = BROWSERS.index(
            self.settings["browser"]) if self.settings["browser"] in BROWSERS else 0
        self.items["CookieFile"].Text = self.settings["cookie_file"]
        self.items["Destination"].AddItems([text for _, text, _ in DESTINATIONS])
        self.items["Destination"].CurrentIndex = [k for k, _, _ in DESTINATIONS].index(self.settings["destination"])
        self.show_folder()
        self.draw_bar(0, "")
        self.refresh()
        self.connect()

    def connect(self):
        handlers = {
            ("Url", "TextChanged"): self.on_url, ("Paste", "Clicked"): self.on_paste,
            ("Format", "CurrentIndexChanged"): self.on_format,
            ("LoginMode", "CurrentIndexChanged"): self.on_login,
            ("Destination", "CurrentIndexChanged"): self.on_destination,
            ("CookieBrowse", "Clicked"): self.on_cookie_browse,
            ("FolderBrowse", "Clicked"): self.on_folder_browse,
            ("FolderAuto", "Clicked"): self.on_folder_auto,
            ("Download", "Clicked"): self.on_download, ("Cancel", "Clicked"): self.on_cancel,
            ("Update", "Clicked"): self.on_update, (WINDOW_ID, "Close"): self.on_close,
        }
        for (element, event), handler in handlers.items():
            self.window.On[element][event] = self.guarded(handler)
        # Timer events have no window, so they are handled on the dispatcher itself.
        self.dispatcher.On.Timeout = self.guarded(self.on_timer)

    def guarded(self, handler):
        """Show errors in the log; Resolve would otherwise hide them."""
        def wrapper(event):
            try:
                handler(event)
            except UserError as error:
                self.log(str(error), "bad")
            except Exception as error:
                file_log(traceback.format_exc())
                self.log("Unexpected problem: %s. Details are in %s" % (error, LOG_FILE), "bad")
        return wrapper

    # ----- Output, also used by the jobs -------------------------------------
    def log(self, text, kind=""):
        file_log(text)
        self.items["Log"].Append('<span style="color:%s">%s</span>' % (
            COLOURS[kind], html.escape(text).replace("\n", "<br>")))

    def set_item(self, number, total):
        self.item, self.total = number, total

    def progress(self, part, text):
        part = min(max(part, 0.0), 1.0)
        if self.total > 1:
            part = (self.item - 1 + part) / self.total
            text = "Item %d of %d: %s" % (self.item, self.total, text)
        state = (int(part * 100), text)
        if state != self.last_progress:             # avoid needless redraws
            self.last_progress = state
            self.draw_bar(part, "%d%%" % state[0])
            self.items["Status"].Text = html.escape(text)

    def draw_bar(self, part, text):
        # Resolve's toolkit has no documented progress bar, so a label is drawn as one.
        stop = min(max(part, 0.0), 0.998)
        self.items["Bar"].StyleSheet = (
            "QLabel { border: 1px solid #444; border-radius: 3px; color: white; background: "
            "qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 %s, stop:%.4f %s, stop:%.4f #1c1c1e, "
            "stop:1 #1c1c1e); }" % (("#3a7bd5" if part > 0 else "#1c1c1e"), stop,
                                    ("#3a7bd5" if part > 0 else "#1c1c1e"), stop + 0.001))
        self.items["Bar"].Text = text

    # ----- Keeping the controls consistent -----------------------------------
    def current_format(self):
        return "mp3" if self.items["Format"].CurrentIndex == 1 else "mp4"

    def refresh(self):
        items, busy = self.items, self.job is not None
        spotify = self.link["platform"] == "Spotify"
        fmt = "mp3" if spotify else self.settings["format"]
        if self.current_format() != fmt:
            items["Format"].CurrentIndex = 1 if fmt == "mp3" else 0
        if self.shown_format != fmt:
            self.shown_format = fmt
            names = [name for name, _ in QUALITY[fmt]]
            items["Quality"].Clear()
            items["Quality"].AddItems(names)
            saved = self.settings["quality_" + fmt]
            items["Quality"].CurrentIndex = names.index(saved) if saved in names else 0

        platform = self.link["platform"]
        colour = {"": "", "Unsupported": "bad"}.get(platform, "good")
        items["Platform"].Text = '<b style="color:%s">%s</b>' % (COLOURS[colour], platform or "-")
        items["Note"].Text = html.escape(
            "Spotify audio is copy-protected, so the matching audio is downloaded from YouTube. "
            "That is why only MP3 is available." if spotify else self.link["note"])

        login = LOGIN_MODES[max(items["LoginMode"].CurrentIndex, 0)][0]
        items["Format"].Enabled = not busy and not spotify
        items["Whole"].Enabled = not busy and self.link["multi"]
        items["Browser"].Enabled = not busy and login == "browser"
        items["CookieFile"].Enabled = login == "file"
        items["CookieBrowse"].Enabled = not busy and login == "file"
        for name in ("Url", "Paste", "Quality", "Destination", "Folder", "FolderBrowse", "LoginMode", "Update"):
            items[name].Enabled = not busy
        items["FolderAuto"].Enabled = not busy and self.settings["destination"] == "project"
        items["Download"].Enabled = not busy and platform not in ("", "Unsupported")
        items["Cancel"].Enabled = busy

    def project_id(self):
        try:
            return self.bridge.project().GetUniqueId() or ""
        except UserError:
            return ""

    def show_folder(self):
        """Fill in the folder that belongs to the chosen destination."""
        destination = self.settings["destination"]
        if destination == "project":
            self.folder_project = self.project_id()
            self.auto_folder = self.bridge.project_media_folder(
                [self.settings["folder_music"], self.settings["folder_sfx"], fallback_folder()]
            ) or fallback_folder()
            folder = self.settings["project_folders"].get(self.folder_project) or self.auto_folder
        else:
            folder = self.settings["folder_" + destination]
        self.items["Folder"].Text = folder

    def store_folder(self):
        """Remember the folder on screen for the destination (and project) it belongs to."""
        folder = self.items["Folder"].Text.strip().strip('"')
        destination = self.settings["destination"]
        if destination != "project":
            self.settings["folder_" + destination] = folder
        elif folder in ("", self.auto_folder):
            self.settings["project_folders"].pop(self.folder_project, None)
        elif self.folder_project:
            self.settings["project_folders"][self.folder_project] = folder

    def save_settings(self):
        items = self.items
        if self.link["platform"] != "Spotify":
            self.settings["format"] = self.current_format()
        quality = items["Quality"].CurrentText
        if self.shown_format and quality in dict(QUALITY[self.shown_format]):
            self.settings["quality_" + self.shown_format] = quality
        self.settings["login_mode"] = LOGIN_MODES[max(items["LoginMode"].CurrentIndex, 0)][0]
        self.settings["browser"] = BROWSERS[max(items["Browser"].CurrentIndex, 0)]
        self.settings["cookie_file"] = items["CookieFile"].Text
        self.store_folder()
        try:
            write_json(SETTINGS_FILE, self.settings)
        except OSError as error:
            file_log("Settings not saved: %s" % error)

    # ----- Events ------------------------------------------------------------
    def on_url(self, event):
        link = classify_url(self.items["Url"].Text)
        if link == self.link:
            return
        self.link = link
        # A pure playlist or album link almost always means "all of it".
        self.items["Whole"].Checked = link["only_list"]
        self.refresh()

    def on_paste(self, event):
        self.items["Url"].SelectAll()
        self.items["Url"].Paste()
        self.on_url(event)

    def on_format(self, event):
        # Also arrives after the script's own changes, so only act on real ones.
        if self.link["platform"] != "Spotify" and self.current_format() != self.settings["format"]:
            self.save_settings()
            self.refresh()

    def on_login(self, event):
        self.refresh()

    def on_destination(self, event):
        # Also arrives after the script's own changes, so only act on real ones.
        chosen = DESTINATIONS[max(self.items["Destination"].CurrentIndex, 0)][0]
        if chosen != self.settings["destination"]:
            self.store_folder()                     # keep what was typed for the old one
            self.settings["destination"] = chosen
            self.show_folder()
            self.save_settings()
            self.refresh()

    def on_cookie_browse(self, event):
        path = self.fusion.RequestFile()
        if path:
            self.items["CookieFile"].Text = str(path)
            self.save_settings()

    def on_folder_browse(self, event):
        path = self.fusion.RequestDir()
        if path:
            self.items["Folder"].Text = str(path).rstrip("\\/") + ("\\" if len(str(path)) <= 3 else "")
            self.save_settings()

    def on_folder_auto(self, event):
        self.settings["project_folders"].pop(self.project_id(), None)
        self.show_folder()
        self.save_settings()

    def on_download(self, event):
        if self.job:
            return
        self.on_url(event)
        if self.link["platform"] in ("", "Unsupported"):
            raise UserError("Paste a YouTube, Spotify or Instagram link first.")
        self.on_destination(event)
        destination = self.settings["destination"]
        if destination == "project" and self.project_id() != self.folder_project:
            self.show_folder()                      # another project was opened meanwhile
        self.save_settings()
        folder = self.items["Folder"].Text.strip().strip('"')
        if not folder and destination != "project":
            raise UserError("Choose your %s folder first: click 'Browse...' next to 'Save to'. It is "
                            "remembered from then on." % ("music" if destination == "music" else "sound effects"))
        folder = folder or self.auto_folder
        if not os.path.isabs(folder):
            raise UserError("'Save to' must be a full folder path, such as D:\\Music.")
        whole = bool(self.link["multi"] and self.items["Whole"].Checked)
        self.log("---- %s: %s" % (self.link["platform"], self.link["url"]))
        self.start(download_job(self, self.bridge, self.link, whole, dict(self.settings), folder))

    def on_update(self, event):
        if not self.job:
            self.log("---- Checking for updates")
            self.start(tools_job(self, list(TOOLS), update=True), "All tools are ready.")

    def on_cancel(self, event):
        if self.job:
            self.finish_by(lambda: self.job.throw(Cancelled()))

    def on_close(self, event):
        self.on_cancel(event)
        self.save_settings()
        self.dispatcher.ExitLoop()

    # ----- Running a job -----------------------------------------------------
    def start(self, job, done_text="Done."):
        self.job, self.done_text = job, done_text
        self.item, self.total, self.last_progress = 1, 1, None
        self.refresh()
        self.timer.Start()

    def on_timer(self, event):
        if not self.job:
            return
        deadline = time.time() + 0.1
        while self.job and time.time() < deadline:
            if self.finish_by(lambda: next(self.job)) is WAIT:
                break

    def finish_by(self, step):
        """Run one step of the job and tidy up if that step ended it."""
        try:
            return step()
        except StopIteration as result:
            self.end(result.value or self.done_text, 1 if not str(result.value).startswith("Failed") else 0)
        except Cancelled:
            self.log("Cancelled.", "warn")
            self.end("Cancelled.", 0)
        except UserError as error:
            self.log(str(error), "bad")
            self.end("Stopped. See the log for the reason.", 0)
        except Exception as error:
            file_log(traceback.format_exc())
            self.log("Unexpected problem: %s. Details are in %s" % (error, LOG_FILE), "bad")
            self.end("Stopped. See the log for the reason.", 0)
        return WAIT

    def end(self, text, part):
        self.job = None
        self.timer.Stop()
        self.draw_bar(part, "100%" if part else "")
        self.items["Status"].Text = html.escape(text)
        self.refresh()

    def run(self):
        self.window.Show()
        absent = missing_tools()
        if absent:
            self.log("First run: installing the helper tools (%s), about 320 MB in total. "
                     "This happens only once." % ", ".join(absent))
            self.start(tools_job(self, list(TOOLS), update=False), "Ready. Paste a link to begin.")
        else:
            self.log("Ready. Paste a link to begin.")
        try:
            self.dispatcher.RunLoop()
        finally:
            if self.job:
                self.job.close()                    # stops any running program
            self.window.Hide()


def main(namespace):
    fusion_app, bmd_module = namespace["fusion"], namespace["bmd"]
    resolve_app = namespace.get("resolve") or bmd_module.scriptapp("Resolve")
    existing = fusion_app.UIManager.FindWindow(WINDOW_ID)
    if existing:                                    # already open: bring it forward
        existing.Show()
        existing.Raise()
        return
    file_log("Started with Python %s" % sys.version.split()[0])
    DownloaderWindow(fusion_app, bmd_module, resolve_app).run()


# Resolve provides "fusion" and "bmd" to scripts started from its menu.
if "fusion" in globals() and "bmd" in globals():
    main(globals())
elif __name__ == "__main__":
    print("Run this from inside DaVinci Resolve: Workspace > Scripts > Direct Downloader")
