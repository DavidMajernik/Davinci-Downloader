# Davinci-Downloader

A DaVinci Resolve script for Windows. Paste a YouTube, Spotify or Instagram link, choose MP4 or MP3, and the file is downloaded, imported into a "Downloads" bin and placed on your current timeline.

Only use it for content you own or have permission to use.

- [Install](#install)
- [Using it](#using-it)
- [Test checklist](#test-checklist)
- [Troubleshooting](#troubleshooting)

## Install

You need Windows 10 (version 1803 or newer) or 11, and DaVinci Resolve Studio.

### 1. Install Python (only if you don't have it)

Resolve needs Python to run `.py` scripts.

1. Open <https://www.python.org/downloads/release/python-31314/>.
2. At the bottom, under **Files**, click **Windows installer (64-bit)** and run it.
3. Tick **Add python.exe to PATH**, then click **Customize installation**, then **Next**.
4. Tick **Install Python 3.13 for all users**, then click **Install**.
5. If Resolve is open, close it and start it again.

Don't use the Python from the Microsoft Store: Resolve may not find it. You don't need `pip` or any Python packages.

### 2. Put the script in Resolve's folder

1. In this repository, click **Direct Downloader.py**, then the **Download raw file** button.
2. Press **Windows + R**, paste this line and press Enter:

   ```
   %APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility
   ```

3. Copy `Direct Downloader.py` into the folder that opens.

`Utility` makes the script available on every page. Use the `Edit` folder next to it instead if you only want it on the Edit page. Don't put it in both.

### 3. Check one Resolve setting

In Resolve, open **DaVinci Resolve > Preferences > System > General** and set **External scripting using** to **Local**. Click **Save** and restart Resolve.

### 4. First start

1. Open a project, then choose **Workspace > Scripts > Direct Downloader**.
2. The first time, the script downloads its helper tools (about 320 MB). Wait for "Ready. Paste a link to begin."

The tools come from their official GitHub release pages, and each download is compared with the checksum GitHub publishes:

| Tool | Purpose | Source |
|---|---|---|
| yt-dlp | Downloads from YouTube and Instagram | [yt-dlp/yt-dlp](https://github.com/yt-dlp/yt-dlp/releases) |
| Deno | JavaScript runtime that yt-dlp needs for YouTube | [denoland/deno](https://github.com/denoland/deno/releases) |
| ffmpeg | Converts video and audio | [yt-dlp/FFmpeg-Builds](https://github.com/yt-dlp/FFmpeg-Builds/releases) (ffmpeg.org itself publishes no `.exe`) |
| spotDL | Reads Spotify details and finds the matching audio | [spotDL/spotify-downloader](https://github.com/spotDL/spotify-downloader/releases) |

They are stored in `%APPDATA%\ResolveDirectDownloader\tools`. To uninstall everything, delete the script and the `%APPDATA%\ResolveDirectDownloader` folder.

## Using it

1. Click **Paste** (or type a link). The platform appears below it.
2. Choose the format and quality. Spotify links are always MP3: Spotify's own audio is copy-protected, so the matching audio comes from YouTube.
3. For a playlist, album or carousel, **Download whole playlist/album** becomes available. If it's off, you get one item.
4. Choose a **Destination**:

   | Destination | Saved in | File name |
   |---|---|---|
   | Music library | Your music folder | `musik_Title.mp3` |
   | Sound effects library | Your sound effects folder | `Title.mp3` |
   | This project only | A `Downloads` folder next to this project's media | `Title.mp3` |

   The first time you choose Music or Sound effects, click **Browse...** to pick that folder. It's remembered from then on. A project without any media yet uses `Videos\Resolve Downloads`.
5. Click **Download**. You can keep working in Resolve.

**Where the clip goes.** If there's enough free space at the playhead, the clip goes there. If it would touch an existing clip on the target tracks (video 1 and audio 1 for MP4, audio 1 for MP3), it goes after the last clip on the timeline instead. A playlist is placed as one continuous run. The log says which rule was used.

Good to know:

- YouTube only offers H.264 up to 1080p. 1440p, 4K and often "Best available" are converted for Resolve, which takes time.
- Spotify tracks take one to two minutes, because spotDL searches carefully. Albums run four tracks at a time.
- The MP3 bitrate sets the file size. It can't add quality that the source doesn't have.
- For a playlist, clips go on the timeline after the last download. If you cancel, finished files stay in the "Downloads" bin.

### Instagram login

Many public posts work without a login. For the rest, choose one under **Instagram login**:

- **Use cookies from browser:** choose the browser you're logged in with. Firefox works best. Chrome and Edge usually block this on Windows.
- **Use cookies.txt file:**
  1. Install the [Get cookies.txt LOCALLY](https://chromewebstore.google.com/detail/get-cookiestxt-locally/cclelndahbckbenkjhflpdbgdldlbecc) extension in Chrome or Edge.
  2. Open instagram.com while logged in, click the extension, then **Export**.
  3. Choose that file in the window.

A cookies file gives access to your account, so treat it like a password. Instagram can limit accounts that download a lot.

## Test checklist

| # | Do this | Expected result |
|---|---|---|
| 1 | One YouTube video, MP4, 1080p | Lands on video 1 and audio 1 |
| 2 | The same video as MP3 | Lands on audio 1 only |
| 3 | A short YouTube playlist, box ticked | "Item X of Y", then all clips in order |
| 4 | A Spotify track | MP4 is disabled; the MP3 has title, artist, album and cover |
| 5 | A Spotify album, box ticked | All tracks, in album order |
| 6 | A public Instagram reel | Works without a login |
| 7 | A login-only Instagram post, without and then with a login | First a message asking for a login, then the download |
| 8 | Playhead in an empty area | Log: "AT THE PLAYHEAD" |
| 9 | Playhead on top of a clip | Log: "AFTER THE LAST CLIP"; the old clip is unchanged |
| 10 | Close all timelines (or use a new project) | Added to the Media Pool only, with a message |
| 11 | Turn off Wi-Fi, then download | "No internet connection", and Resolve keeps working |
| 12 | Destination Music, then Sound effects | Each file is in its own folder; only the music file starts with `musik_` |

## Troubleshooting

**The script isn't in the menu, or nothing happens when I click it.** Resolve didn't find Python, or the file is in the wrong folder.
- Check that the file ends in `.py`, not `.py.txt`, and is in the folder from step 2.
- Install Python from python.org as in step 1, for all users, 64-bit. Then restart Resolve.
- Open **Workspace > Console** and click **Py3**. If it reports that Python is missing, Resolve can't see your installation.

**Downloads suddenly fail, or "The site may have changed".** yt-dlp is out of date. Click **Check for updates** and try again. If it still fails, wait a day or two; fixes usually follow quickly.

**"Windows would not let the downloader read that browser's cookies".** Chrome and Edge lock their cookies. Use Firefox or a cookies.txt file, as described under [Instagram login](#instagram-login).

**Instagram still refuses with a login.** The saved login has expired. Log in again in the browser, or export a new cookies.txt. Also check that the account can see the post.

**"ffmpeg is missing", or a tool could not be started.** Click **Check for updates**. If it happens again, your antivirus may have removed the file: allow the folder `%APPDATA%\ResolveDirectDownloader\tools`.

**Wrong song from Spotify.** spotDL picks the closest match on YouTube, and sometimes that's another version. Paste the right YouTube link and choose MP3.

**Resolve refuses to import the file.** Drag the file from the "Saved:" path in the log into the Media Pool. If that fails too, download it again at 1080p.

**"Video track 1 is locked".** Unlock the track, then drag the clip in from the "Downloads" bin.

**Anything else.** Full details are in `%APPDATA%\ResolveDirectDownloader\log.txt`. It contains the links you downloaded, so read it before sharing it.

## For developers

Everything is in `Direct Downloader.py`. `python -m unittest discover tests` checks the link, timecode, placement, naming and frame-rate logic without Resolve. Tested with DaVinci Resolve Studio 21.0.2.

Behaviour of Resolve 21 that isn't in its scripting README:

- Timer events arrive at `dispatcher.On.Timeout`, not at a handler named after the timer.
- `RunLoop()` blocks all other Python threads while it waits, so the script uses subprocesses, log files and a timer instead of threads.
- `AppendToTimeline()` also returns an item for locked or missing tracks, and shortens a clip that would overlap another. The script checks beforehand and reads the track afterwards.
- `GetCurrentTimecode()` returns nothing on the Media and Fusion pages, so the script switches to the Edit page there.
