# Third-Party Notices

This project incorporates and adapts techniques and code derived from the
following open-source project:

## bilibili-watch-mcp

- Repository: https://github.com/Liber1917/bilibili-watch-mcp
- License: MIT License
- Copyright (c) 2026 bilibili-watch-mcp contributors
- Adapted components in `bili_watch/bilibili.py`:
  - Sprite contact sheet fetching (`/x/player/videoshot`) and ffmpeg luma-based
    active cell counting (`_sprite_cell_luma`, `_count_sprite_cells`)
  - Compact per-minute SRT folding (`compact_srt`)
  - Login-free metadata and danmaku fetching patterns

The MIT License text of `bilibili-watch-mcp`:

> Permission is hereby granted, free of charge, to any person obtaining a copy
> of this software and associated documentation files (the "Software"), to deal
> in the Software without restriction, including without limitation the rights
> to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
> copies of the Software, and to permit persons to whom the Software is
> furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all
> copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
> IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
> FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
> AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
> LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
> OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
> SOFTWARE.
