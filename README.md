# livephoto-pair-check

[![CI](https://github.com/Fcp888/livephoto-pair-check/actions/workflows/ci.yml/badge.svg)](https://github.com/Fcp888/livephoto-pair-check/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

**Audit Apple Live Photos after migration and copy confirmed pairs into a separate folder.** Match HEIC/JPEG stills and MOV/MP4 clips across folders by Apple’s embedded `ContentIdentifier`. Python 3.10+ with **zero required runtime dependencies**.

**把 iPhone 照片迁到 Windows、移动硬盘或 NAS 后，检查实况照片有没有丢半边，再把确认配对的文件复制到独立目录。** 只需要 Python 3.10+，原文件保持不变。

[English](#english) · [中文说明](#中文说明) · [MIT](LICENSE)

![livephoto-pair-check privacy-safe offline HTML audit report](docs/report.png)

## English

### Quick start

```sh
python -m pip install .
livephoto-pair-check scan ./Photos --csv pairs.csv --report audit.html
livephoto-pair-check scan ./Photos --no-exiftool --json
```

The read-only audit returns `0` for a clean scan, `1` for conflicts or orphans, and `2` for a CLI or I/O error.

### Copy confirmed pairs in v0.2.0

```sh
livephoto-pair-check copy-paired ./Photos --out-dir ./Paired --no-exiftool --json
livephoto-pair-check copy-paired ./Photos --out-dir ./Paired --no-exiftool --apply
```

The first command previews the export without creating files or directories. Review the names, then run the second command to copy. Only `--apply` writes. The source and destination must be separate directories. Neither may contain the other.

- Only `confirmed_pair` entries qualify. For example, `A/IMG_0001.heic` and `B/renamed.mov` become `IMG_0001.HEIC` and `IMG_0001.MOV` in one flat directory.
- The still supplies the stem. Existing and planned stems are reserved case-insensitively. Both files get the same suffix (`_2`, `_3`, …) if needed, including on repeat runs. Existing files are never overwritten.
- `copy2` preserves timestamps where supported. Both staged copies must match their sources by SHA-256 before publication. Unix destinations must support hard links within the destination directory. No links to originals are created.
- Add `--json` for the plan or results, including hashes after copying. Exit `0` means the preview or copy succeeded, even if some files were skipped. Exit `2` indicates an error. Previously completed pairs remain in place.

### What it parses (pure Python stdlib)

- **JPEG** follows `APP1` Exif → ExifIFD (`0x8769`) → MakerNote (`0x927C`) → `Apple iOS` tag `0x0011` in either byte order (`II` or `MM`).
- **HEIC / HEIF** reads the `Exif` item via `meta` → `iinf`/`iloc` and honors the TIFF header offset.
- **MOV / MP4** skips `mdat` and looks up `com.apple.quicktime.content.identifier` in `keys` and `ilst` under `moov/meta` or `moov/udta/meta`.
- The built-in readers limit stills to 128 MiB, `moov` payloads to 64 MiB and HEIC Exif extents to 8 MiB total per metadata box. Missing or unreadable IDs cannot confirm a pair.
- Both commands can use ExifTool if available on PATH (`winget install -e --id OliverBetz.ExifTool`, `brew install exiftool`, or `sudo apt install libimage-exiftool-perl`). Use `--no-exiftool` to disable this fallback.

### Conservative classification

| Status | Meaning |
| --- | --- |
| `confirmed_pair` | Exactly one still and one video share an identifier, even across folders. |
| `possible_pair` | The folder and stem match, but at least one identifier is missing. Edited names like `IMG_E1234` also match `IMG_1234`. |
| `conflict` | Duplicate identifiers or mismatched IDs on the same stem. |
| `orphan_motion` / `orphan_still` | A file with a Live Photo identifier has no matching counterpart. |
| `regular_media` | Unmatched media without a Live Photo identifier. |

## 中文说明

```powershell
python -m pip install .
livephoto-pair-check scan D:\iPhoneBackup --csv pairs.csv --report 实况体检.html
```

只读扫描按 Apple `ContentIdentifier` 跨目录配对。只有一个静态图和一个视频共享同一标识时，才会确认为 `confirmed_pair`。同目录下的 `IMG_E1234.JPG` 与 `IMG_1234.MOV` 如果缺少标识，只列为可能配对。重复或不一致的标识会列为冲突。HTML 报告不嵌入缩略图，分享前请检查文件路径。

`scan` 退出码 `0` 表示没有冲突或孤立组件，`1` 表示发现冲突或孤立组件，`2` 表示参数或读写错误。

### v0.2.0 复制已确认的配对

```powershell
livephoto-pair-check copy-paired D:\iPhoneBackup --out-dir E:\Paired --no-exiftool --json
livephoto-pair-check copy-paired D:\iPhoneBackup --out-dir E:\Paired --no-exiftool --apply
```

第一条命令只预览，不创建目录或文件。核对目标文件名后运行第二条，只有加上 `--apply` 才会复制。源目录和目标目录不能相同，也不能互相包含。

- 仅复制 `confirmed_pair`，全部平铺到目标目录。以静态图文件名为准，扩展名转大写，例如 `IMG_0001.HEIC` 和 `IMG_0001.MOV`。
- 已有和计划中的文件名按主名忽略大小写避重。遇到重名或重复运行时，两份副本一起加 `_2`、`_3` 等后缀，绝不覆盖已有文件。
- 使用 `copy2` 在文件系统支持的范围内保留时间戳。两份临时副本都通过源文件 SHA-256 校验后才使用最终文件名。Unix 系统的目标目录须支持硬链接，副本与原件相互独立。
- `--json` 可查看计划，配合 `--apply` 可查看校验值。`copy-paired` 预览或复制成功返回 `0`，跳过未确认文件不算失败。出错返回 `2`，已完成的配对保留。

内置解析器支持大小端 Apple MakerNote、带非零 TIFF 偏移的 HEIC，以及 `moov/meta` 和 `moov/udta/meta` 两种视频结构。静态图上限为 128 MiB，`moov` 内容上限为 64 MiB，每个 HEIC 元数据框的 Exif 数据合计上限为 8 MiB。默认可调用本机已有的 ExifTool 兜底，加 `--no-exiftool` 仅用标准库。

## Development / 测试

```text
src/livephoto_pair_check/
  cli.py        CLI arguments, help examples, exit codes, JSON/file I/O
  scanner.py    Read-only directory scan and conservative Live Photo pairing
  copying.py    Flat export planner, staging, SHA-256 verification, publish/rollback
  report.py     Terminal next-step summaries, CSV manifest, offline HTML report
  metadata.py   Extension dispatch and optional ExifTool fallback adapter
  isobmff.py    Pure stdlib ISO BMFF / QuickTime readers (HEIC, MOV/MP4)
  exif.py       Pure stdlib Exif / TIFF / Apple MakerNote / JPEG readers
tests/
  test_livephoto.py
```

```sh
python -m unittest discover -s tests -v
python -m unittest -v
```

[MIT](LICENSE) © Fcp888
