# drive.py

drive.py v0.997 - background scanning, scan statistics, video conversion, faster history, filename navigation and bookmark previews

Multithreaded disk file comparison tool for verification and MD5 checksum reporting.

- **drive.py** — CLI disk analyzer.
- **drive-tui.py** — prompt_toolkit TUI for browsing the disk database and live drive maps.

[![drive.py scanner map](https://raw.githubusercontent.com/web3cryptowallet/drive-py/master/assets/console-4.png)](https://asciinema.org/a/cU8hD5HZ4d9o7DsJ)


![drive.py image and video preview](https://raw.githubusercontent.com/web3cryptowallet/drive-py/master/assets/console-5.png)

![drive.py main](https://raw.githubusercontent.com/web3cryptowallet/drive-py/master/assets/console-1.png)
![drive.py file compare](https://raw.githubusercontent.com/web3cryptowallet/drive-py/master/assets/console-2.png)

## Prerequisites
- Python 3.10 or newer
- uv (runs the prompt_toolkit TUI)
- Node.js (required for the web viewer)

## Run drive-tui.py

From the project directory, run `./run.sh` to open the terminal file browser.

**Optional Python plugins**

Set `"plugin_dirs": ["examples/plugins", "~/.config/drive-py/plugins"]` in
the SETTINGS JSON block of `config.sh` and restart. Include only directories
you trust and that exist. Plugins execute with your account permissions.
The default `[]` disables loading. The [example](examples/plugins/notes.py)
opens `.note` and `.notes` files with **Enter** or **w**. To create one, press
**Shift+W** in Files, type a name such as `tasks` and press **Enter**.
The editor opens `tasks.note` in the current directory. Try
[the sample checklist](examples/tasks.note). Type `[] title`, switch panes
with **Tab**, toggle with **Space** in the tree and save with **Ctrl+S**.
See [Notes](FEATURE-notes.md) for the LiveComment format.

Press **F9** or **Shift+P** for the plugin list and Info pane.
`"plugin_sort_by_name": true` sorts this list by displayed name across directories.
Set it to `false` for registration order. Neither choice affects Files or plugin priority.
In this view,
**h** or **F1** opens plugin help. If installed, add `"../drive-py-fs"` to
`plugin_dirs` for disk readers and image and FFmpeg extension labels.
Open trusted `.img`, `.dd`, `.dmg`, `.vdi` or `.vmdk` images with **Enter**.
The **↳** marks browsable images. The row shows **...opening** and the current stage.
Open a partition folder to browse guest files read-only. Detected partitions
with unknown or unsupported filesystems are also listed. Press **s** to catalog
them under paths such as `~fs-vdi0:disk.vdi/1-ext4/guest/file`. **F7** shows each alias and its image file. Select a mapping and press
**Enter** to select that file in Files.
Select **..** at the image root to see size and directory attributes above the reader,
format version and partition
details in Quickview. Quickview prompts for a password for supported encrypted
volumes. A disconnected image marked with a red circle opens its saved file list after it has been cataloged.
Use **..** to leave the image. Starting without a path restores the last image
folder and selected row, using the saved catalog if the image is disconnected.
Dissect detects each filesystem and selects its plugin. UDIF DMGs require
`qemu-img` with DMG support and temporary space for a decoded copy.
The list uses `fs::` for filesystem handlers and `ext::` for extension plugins.
DD and IMG use `ext::disk::image`. Media plugins are `ext::media::image`,
`ext::media::sound` for audio, and `ext::media::ffmpeg` for video.
`ext::osx::dmg` opens Apple disk images and delegates their filesystems to the shared reader.
**(new)** marks a plugin with no registrations.
See the [plugin API](FEATURE-plugins.md).

Folder navigation batches catalog lookups and duplicate counts, reusing metadata
from the directory listing. Empty-folder checks update in the background during
interactive navigation. See [navigation performance](FEATURE-realtime-drive-scanner.md).

**F1** opens context Help; **F3** cycles hex/string/image preview (`s` opens/hides Scan); **F10** quits. The bottom shortcut bar shows assigned function keys and hides
while the scan status line is shown. See [function keys](FEATURE-function-keys.md).

Click **Name**, **Size**, **Files** or **Dups** in the file table to sort.
Click the active header again to reverse the order. **Files** orders folders
by descendant file count. Folders stay above files and selection follows the item.

**z** cycles file sorting: name → size → dups → dups-size → size-dups.
Numeric fields sort highest first; combined modes use primary/secondary keys.
The title shows the active mode. See [file sorting](FEATURE-file-sort.md).

F7 shows drive paths and the fragment map (`path → database`), with statistics at the bottom:
`path : files-to-move/files, bytes-to-move/bytes` (MB, GB, etc.). Statistics use
the same report as `./run.sh --map-fragments --fragment-stats` and load in the
background on every opening; last results are cached in SQLite and displayed while refreshing.
Discovered fragment paths are saved in a SQLite inventory and stay visible after
unmount/restart. Fragment prefixes are green when their resolved drive path exists, red when
missing. Database filenames independently show green if the SQLite file exists,
red if missing. Configured aliases share the fragment rows;
there is no separate Configured drives section.
Esc or F7 closes. `o` toggles one/all expansion depth.
See [mapping controls](FEATURE-drive-mappings.md).

Ctrl+Delete opens **Delete multiple entries (queued)** for marked entries (or the
cursor item), with both options checked and Add to queue focused. Progress supports
Escape to stop; completed additions remain in Actions for Apply. See
[bulk removal queue](FEATURE-queued-delete.md). Removal confirmations share
compact red panels with white borders, gold titles, centered buttons and shadows.

Ctrl+D resets scan information for selected files still on disk; they remain
orange until rescanned with `s`. SQLite cleanup avoids decoding unrelated saved
scan payloads. See [database reset details](FEATURE-database-trash.md).
The launcher uses uv to install dependencies and starts with a SQLite catalog.
Set `"db_dir": ""` and `"db_filename": "drivevfs"` in the `SETTINGS JSON`
section of `config.sh` to choose the SQLite directory and filename. Relative
directories use the launch working directory; empty means that directory.
`~` and symlink directories are supported. Changing the setting does not move existing data. See
[database path configuration](FEATURE-database-path.md).
Set `"db_fragments_auto": true` to build fragment routes from Linux mounted drives and enabled configured aliases,
including offline drives. CLI previews and F7 share the saved map. F7 refreshes
mount discovery when opened; top drive mappings show mount/path availability,
while fragment prefixes show path presence and database filenames show SQLite-file
presence independently.
The virtual `/` listing also shows enabled configured aliases before scanning or
visiting them. Renaming an alias does not rename saved catalog records; old
catalog roots remain visible.
Preview with `./run.sh --map-fragments`; add `--fragment-stats` for a slower
read-only count of files and bytes that need to move (`files_to_move`,
`bytes_to_move`), alongside total files/bytes per planned fragment. Activate new routes with
`./run.sh -refragment`. Explicit fragment entries override generated routes.
Map discovery remembers proposals in an existing coordinator without creating or
activating fragment files. Inventory metadata writes require a writable catalog;
missing coordinator files are not created by CLI preview.
`./run-fragment-stats.sh` runs this report. Every 3 seconds of counting,
progress writes `<path> <files scanned> <size scanned>` to stderr, with cumulative
counts and readable size units. An initial `/ 0 0 bytes` line prints immediately
before opening the catalog. Final JSON stays on stdout.
See [automatic drive fragments](FEATURE-auto-drive-fragments.md).
Pass a directory to browse or `-d` to load scan logs:

```bash
./drive-tui.py ~
./drive-tui.py ~/mypath
./run.sh
./run.sh /path/to/browse
./run.sh -d /path/to/logs
```

See [Help](help.md) for more options and keyboard controls.

## Run drive.py

```bash
usage: drive.py [-h] [-s SRC] [-d DST] [-f FILE] [-e EXCLUDE] [-n NOTREE] [-t THREADS] logdir

Compare directories. Usage examples:
  drive.py -s <src>.. <logdir> # scan dirs only
  drive.py -s <src>.. -d <dst>.. <logdir> # compare dirs
  drive.py -f <log>.. -e <dir>.. <logdir> # compare logs

positional arguments:
  logdir                Log directory path

options:
  -h, --help            show this help message and exit
  -s SRC, --src SRC     Source directory path
  -d DST, --dst DST     Destination directory path
  -f FILE, --file FILE  Log file path
  -e EXCLUDE, --exclude EXCLUDE
                        Exclude dir for scanning (with -f)
  -n NOTREE, --notree NOTREE
                        No files tree
  -t THREADS, --threads THREADS
                        Number of threads for file hashing
```

## Run demo: Build demo report

Just try this demo:
```bash
./drive.py -s test0/t0 -d test0/t1 log-test0
```

## Megadisks demo

Browse synthetic disks, files, and backup duplicates in the TUI:

```bash
./run-megadisks.sh
```

Requires uv and generated `log-megadisks/` data.

## Navigate source with LiveComment

Python, shell and archived CSS source includes descriptive LiveComment blocks,
including tests and the archived Textual UI. With LiveComment installed, run
`livecomment --path .` from the repository root to navigate the source, or pass
an individual source file. See [coverage and validation](FEATURE-livecomment.md).

## Run demo: View demo log files in your browser 

1. Install LiveComment
```bash
npm i -g livecomment
```
2. Start LiveComment web server
```bash
livecomment --path log-test0
```
3. Open http://localhost:3070/
```bash
open http://localhost:3070/
```

![log-test0](https://raw.githubusercontent.com/web3cryptowallet/drive-py/master/assets/llog-demo.jpg)

### Dump log files to shell
```bash
$ cd log-test0/

# Differences log llog-diff.sh

$ cat llog-diff.sh 

# test0/t0 [
src= fileA md5-diff file c6f057b86584942e415435ffb1fa93d4
dst= fileC missed file d41d8cd98f00b204e9800998ecf8427e
dst= fileA md5-diff file 202cb962ac59075b964b07152d234b70
# test0/t0 ]

# All files llog-llogfiles.sh

$ cat llog-llogfiles.sh 

# files [
MD5 d41d8cd98f00b204e9800998ecf8427e test0/t0 fileB 0
MD5 c6f057b86584942e415435ffb1fa93d4 test0/t0 fileA 3
MD5 d41d8cd98f00b204e9800998ecf8427e test0/t1 fileC 0
MD5 d41d8cd98f00b204e9800998ecf8427e test0/t1 fileB 0
MD5 202cb962ac59075b964b07152d234b70 test0/t1 fileA 3
# files ]

# Resume llog-proc.sh 

$ cat llog-proc.sh 

# process [
PROCESS test0/t0 -> test0/t1
# process ]
# total [
src_files:2
src_dirs:0
src_size:3
dst_files:3
dst_dirs:0
dst_size:3
# total ]
```

## Tests

Run the regression suite with:

```sh
.venv/bin/python -m unittest discover -s tests -v
```

Redis tests require the Python `redis` package and `redis-server` on `PATH`
(or an executable path in `REDIS_SERVER`). They start and stop a private server
using a temporary Unix socket with persistence disabled. If either dependency
is missing, Redis tests are skipped. To run only Redis tests:

```sh
.venv/bin/python -m unittest discover -s tests -p 'test_redis.py' -v
```

Redis coverage reuses SQLite navigation assertions and compares node metadata,
directory sizes, and duplicate indexes with SQLite. It also checks reopening
and empty trees. Incremental updates remain SQLite-only.

## TODO

- TODO: files: Page up/down keys navigation (DataTable)
- TODO: actionsview: Delete key - remove from actlions list
- TODO: actionsview: highlight dir
- TODO: Shift-Delete: Select files to remove (DataTable, space select, multiple options)
- TODO: Config: -c config.sh arg 
- TODO: Config: config.sh section DB=mysql and LLOGSEARCHPATH=../llogd/:../llogd1/

## FAQ

### Why is the config in Livecomment format instead of JSON?

> Why is the config in Livecomment format instead of JSON?

Livecomment is an extensible format that can store multiple types of data. It supports both traditional Linux-style configuration formats (such as `fstab`-style mappings and plain text) as well as structured data like JSON, allowing different configuration styles to coexist in a single format.

## Keys

See [Help](help.md) for keys, navigation and detailed controls.

## Version History

See [Version History](VERSION-HISTORY.md).

## License
MIT

## Author
Github [@web3cryptowallet](https://github.com/web3cryptowallet)

Twitter [@web3wallet](https://twitter.com/web3wallet)

## Contribute
Just add an issue and push pull request

## Contact

[web3future@protonmail.com](mailto:web3future@protonmail.com)

## Sponsorship

If you appreciate this project, please star it on GitHub and/or sponsor on GitHub or donate crypto below.

Looking for sponsors to help fund development.

BTC 💰
18Bth1u3pSJzPrCf21tx1F6iSzA2fgKdfU

SOL Solana 💰
9gLVQr97baX3KrG9DyaUDd5FwXaiLcDuU6CK5RCNMnWu

ETH Ethereum 💰
0x072c709a8Ad95Fc182e0E2EEF834C3d944122f0b

USDT Ethereum 💰
0x072c709a8Ad95Fc182e0E2EEF834C3d944122f0b

DOGE Dogecoin 💰
DJP8425i4sGT4tSEXwEDRPJb4vJBGroJs6

LTC Litecoin 💰
ltc1q69gg9udgqnky60n7mfzfaj0w7lu80ujx6fysly

TRX Tron 💰
TLjkoQfnu7aRRbVRkEYN1vZPzW7ntuM4tn


## License

[MIT](https://github.com/web3cryptowallet/drive-py/blob/main/LICENSE)


<a href="https://www.star-history.com/?repos=web3cryptowallet%2Fdrive-py&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=web3cryptowallet/drive-py&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=web3cryptowallet/drive-py&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=web3cryptowallet/drive-py&type=date&legend=top-left" />
 </picture>
</a>

## Recomended projects

- [livecomment](https://github.com/d08ble/livecomment) project
- [bitchatX21](https://github.com/goldenwebb/bitchatX21) a better version of Bitchat for iOS

*AI Assisted*
File controls: Enter opens the format default preview (hex for unknown files,
string for common text types, image for supported images); defaults are stored
in the database. F3 cycles preview modes and reopening resets the default. Hex includes ASCII on
the right and fits bytes per row to pane width. Shift+PageUp/Shift+PageDown page forward/backward through file offsets within
the fixed hex/string preview frame, from Files or Info focus. ASCII has no added pipe separators.
Delete confirms marked items with checked **Remove file now** / **Remove from db**
options. Uncheck the first to queue for Actions/Apply. Ctrl+D remains database-only.
Ctrl+U swaps panels; Ctrl+N toggles missing files. Files and duplicate presence
colors update periodically after external deletions. SQLite instances hold a
`.lock` sidecar OS lock. A red lock and green/red process circle appear only
when **another instance** holds it, on a waiting screen before the database opens.
Click for database, lock-file, other PID and lock-state details. Startup continues
when released; q/F10 cancels. This instance's own lock is hidden.
See [file controls and lock details](FEATURE-file-controls.md).

Path navigation: `[` / `]` go back/forward through visited directories. Click the
right-aligned `< >` in the file table’s top border for the same actions. The path row keeps
the ending of long paths (`...pathend`). Unavailable history paths are skipped
with one notification per navigation action. See [FEATURE-path-history.md](FEATURE-path-history.md).

`./copy-dir.sh SOURCE DESTINATION` copies with rsync and `.gitignore` exclusions,
including `FEATURE*` documentation even when ignored. Ignored parent directories
stay excluded. See [copy utility](FEATURE-copy-directory.md).

*AI-Independet code. Created through human work*
