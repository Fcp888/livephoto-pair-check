# livephoto-pair-check

[![CI](https://github.com/Fcp888/livephoto-pair-check/actions/workflows/ci.yml/badge.svg)](https://github.com/Fcp888/livephoto-pair-check/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

**Verify Apple Live Photo integrity after copying iPhone libraries to Windows, external drives, or NAS.** Matches still images (`HEIC`/`JPEG`) and motion clips (`MOV`/`MP4`) by Apple's embedded `ContentIdentifier` UUID — not just filename — with **zero mandatory dependencies** (no ExifTool required on Windows!). 100% read-only.

**把 iPhone 照片迁到 Windows、移动硬盘或 NAS 后，一键检查实况照片（Live Photo）有没有拆散、改名失配或丢半边。** 纯标准库解析 Apple `ContentIdentifier` UUID（Windows 无需另装 ExifTool），绝不修改或删除任何照片。

[English](#english) · [中文说明](#中文说明) · [MIT](LICENSE)

![livephoto-pair-check privacy-safe offline HTML audit report](docs/report.png)

## English

### Quick start

```sh
python -m pip install .
livephoto-pair-check scan ./Photos --csv pairs.csv --report audit.html
livephoto-pair-check scan ./Photos --no-exiftool --json
```

Exit codes: `0` = no conflicts or orphaned Live Photo parts, `1` = conflicts or orphaned MOV/still components found, `2` = CLI or I/O error.

### What it parses (pure Python stdlib)

- **JPEG**: `APP1` Exif → ExifIFD (`0x8769`) → MakerNote (`0x927C`) → `Apple iOS` tag `0x0011` (`ContentIdentifier`).
- **HEIC / HEIF**: ISOBMFF `meta` → `iinf`/`iloc` `Exif` item → Apple MakerNote tag `0x0011`.
- **MOV / MP4**: Streaming top-level QuickTime box walk (never loads giant `mdat` payloads into RAM) → `moov` → `meta` → `keys` (`com.apple.quicktime.content.identifier`) + `ilst`.
- Automatically uses `exiftool` as an optional fallback when present on PATH (disable with `--no-exiftool`).

### Conservative classification

- **`confirmed_pair`**: One still and one video share the exact same `ContentIdentifier`, even after renaming or moving into different subfolders.
- **`possible_pair`**: Same folder & canonical stem (handles `IMG_E1234` edited variants) when metadata is absent on at least one side.
- **`conflict`**: Duplicate `ContentIdentifier` across multiple stills/videos, or same filename stem carrying conflicting UUIDs.
- **`orphan_motion` / `orphan_still`**: Proven Live Photo component (carries `ContentIdentifier`) missing its counterpart.
- **`regular_media`**: Ordinary photos/videos without Live Photo metadata — **never falsely flagged as broken.**

## 中文说明

```powershell
python -m pip install .
livephoto-pair-check scan D:\iPhoneBackup --csv pairs.csv --report 实况体检.html
```

- **按真实元数据配对**：即使 `HEIC`/`JPG` 与 `MOV` 被改名或拆到不同子目录，也能凭 Apple `ContentIdentifier` 精确识别；普通非实况照片不会误报为“丢视频”。
- **Windows 开箱即用**：纯标准库解析 JPEG / HEIC / MOV（流式跳过视频 `mdat` 数据体，大视频也不爆内存）；装有 `exiftool` 时自动作为兜底。
- **隐私安全与零破坏**：全程只读，绝不移动或重命名原文件；HTML 报告不嵌入任何缩略图、严格 CSP（`default-src 'none'`）与全量转义。退出码 `0` 正常、`1` 检出冲突或孤立实况组件、`2` 参数或读取错误。

## Development / 测试

```sh
python -m unittest discover -s tests -v
```

[MIT](LICENSE) © Fcp888
