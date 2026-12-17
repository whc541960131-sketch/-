from __future__ import annotations

import hashlib
import json
import posixpath
import re
import shlex
import subprocess
import tempfile
import uuid
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
import os

from ai_shadowbot.archive_photos import flatten_photos


WORKBENCH_ROOT = Path("D:/采集工作台")
PHOTO_DIRECTORY = "/sdcard/DCIM/奢当家"
BRAND_LABELS = {
    "爱马仕": r"爱马仕|Herm[eè]s",
    "CHANEL": r"香奈儿|Chanel",
    "LV": r"路易威登|Louis\s*Vuitton|(?<![A-Za-z])L[.\s]*V(?![A-Za-z])",
    "DIOR": r"迪奥|Dior",
    "FENDI": r"芬迪|Fendi",
    "GUCCI": r"古驰|古馳|Gucci",
    "MIUMIU": r"Miu\s*Miu|缪缪",
    "巴黎世家": r"巴黎世家|Balenciaga",
    "宝格丽": r"宝格丽|B[UV]LGARI",
    "BV": r"葆蝶家|宝缇嘉|Bottega\s*Veneta|\bBV\b",
}
BRAND_SEARCH = {
    "爱马仕": ("Hermes", "aimashi"),
    "CHANEL": ("Chanel", "xiangnaier"),
    "LV": ("LV", "Louis Vuitton", "luyiweideng"),
    "DIOR": ("Dior", "diao"),
    "FENDI": ("Fendi",),
    "GUCCI": ("Gucci", "guchi"),
    "MIUMIU": ("Miu Miu", "MiuMiu"),
    "巴黎世家": ("Balenciaga",),
    "宝格丽": ("Bulgari", "BVLGARI"),
    "BV": ("Bottega", "Bottega Veneta"),
}

# Reference positions on the 1080 × 2400 phone layout.
FIXED_POINTS = {
    "同行市场": (135, 590),
    "箱包": (347, 1282),
    "筛选": (960, 1390),
    "品牌": (88, 1168),
    "品牌搜索": (480, 346),
    "搜索返回": (980, 173),
    "品牌确认": (901, 2128),
    "筛选确认": (795, 2135),
    "更新时间": (495, 1388),
}



class DownloadTimeout(RuntimeError):
    pass


class MarketCollector:
    def __init__(self, device: str, output: Path, should_stop=None, brand: str = "爱马仕", report_progress=None):
        sdk_adb = Path(os.environ.get("LOCALAPPDATA", "")) / "Android/Sdk/platform-tools/adb.exe"
        self.command = [os.environ.get("LUXLIST_ADB") or (str(sdk_adb) if sdk_adb.is_file() else "adb")]
        if device:
            self.command.extend(["-s", device])
        self.output = output
        if brand not in BRAND_LABELS:
            raise ValueError("不支持的采集品牌")
        self.brand = brand
        self.brand_pattern = re.compile(BRAND_LABELS[brand], re.I)
        self.should_stop = should_stop
        self.report_progress = report_progress
        self.completed = 0
        self.sync_queue = None
        self.sync_task = None
        self.sync_product = None
        trace = os.environ.get("SHADOWBOT_COORDINATE_TRACE")
        self.trace_folder = Path(trace) if trace else None
        self.trace_index = 0
        self.prefer_fast_capture = device == "REDACTED_DEVICE_2"
        self.retry_slow_download = self.prefer_fast_capture
        self.native_long_capture = None
        self.visible_store = ""
        self.width, self.height = 1080, 2400

    def progress(self, step):
        if self.report_progress is not None:
            self.report_progress(step, self.completed)

    def adb(self, *args: str) -> bytes:
        for _ in range(5):
            if self.should_stop is not None and self.should_stop():
                raise InterruptedError("用户已停止采集")
            result = subprocess.run(
                self.command + list(args), capture_output=True, check=False, timeout=15
            )
            if result.returncode == 0:
                return result.stdout
            detail = (result.stderr or result.stdout).decode("utf-8", errors="replace").strip()
            if "no devices" not in detail and "device offline" not in detail:
                break
            time.sleep(1)
        raise RuntimeError(detail or f"ADB {args[0]} 失败（退出码 {result.returncode}）")

    def screen(self):
        remote = "/sdcard/shadowbot-market-ui.xml"
        for _ in range(3):
            try:
                report = self.adb("shell", "uiautomator", "dump", remote)
                if b"dumped to" not in report:
                    time.sleep(.5)
                    continue
                data = self.adb("exec-out", "cat", remote)
                return list(ET.fromstring(data).iter("node"))
            except (ET.ParseError, RuntimeError, subprocess.TimeoutExpired):
                time.sleep(.5)
        raise RuntimeError("无法读取当前手机界面，请确认手机保持解锁")

    def tap(self, node, fixed_step=None):
        bounds = re.findall(r"\d+", node.get("bounds", ""))
        if len(bounds) != 4:
            raise RuntimeError("触控目标没有有效坐标")
        left, top, right, bottom = map(int, bounds)
        if right <= left or bottom <= top:
            raise RuntimeError("触控目标当前不可见")
        x, y = (left + right) // 2, (top + bottom) // 2
        if fixed_step is not None:
            reference_x, reference_y = FIXED_POINTS[fixed_step]
            fixed_x = round(reference_x * self.width / 1080)
            fixed_y = round(reference_y * self.height / 2400)
            if left < fixed_x < right and top < fixed_y < bottom:
                x, y = fixed_x, fixed_y
        if self.trace_folder is not None:
            self.trace_folder.mkdir(parents=True, exist_ok=True)
            self.trace_index += 1
            screenshot = f"{self.trace_index:03d}.png"
            (self.trace_folder / screenshot).write_bytes(self.adb("exec-out", "screencap", "-p"))
            with (self.trace_folder / "coordinates.jsonl").open("a", encoding="utf-8") as trace:
                trace.write(json.dumps({"image": screenshot, "step": fixed_step or node.get("text")
                                       or node.get("content-desc"), "x": x, "y": y,
                                       "bounds": bounds}, ensure_ascii=False) + "\n")
        self.adb("shell", "input", "tap", str(x), str(y))
        time.sleep(0.65)

    def swipe(self, down_page: bool, *, detail_scan=False):
        start, end = (0.80, 0.34) if down_page else (0.34, 0.83)
        if down_page and detail_scan:
            start, end = 0.84, 0.27
        center = str(self.width // 2)
        self.adb("shell", "input", "swipe", center, str(int(self.height * start)),
                 center, str(int(self.height * end)), "420")
        time.sleep(0.55)

    def find(self, label, attempts=1):
        for _ in range(attempts):
            for node in self.screen():
                if label in (node.get("text"), node.get("content-desc")):
                    return node
        return None

    def click(self, label, attempts=4, fixed_step=None):
        node = self.find(label, attempts)
        if node is None:
            raise RuntimeError(f"未找到「{label}」")
        self.tap(node, fixed_step)

    def scroll_to(self, label, down_page, limit=7, minimum_height=1, stop_at=(), *, detail_scan=False):
        for attempt in range(limit):
            nodes = self.screen()
            if down_page and stop_at:
                self.visible_store = self.store_from_nodes(nodes) or self.visible_store
            for node in nodes:
                if label not in (node.get("text"), node.get("content-desc")):
                    continue
                bounds = re.findall(r"\d+", node.get("bounds", ""))
                if len(bounds) == 4 and int(bounds[3]) - int(bounds[1]) >= minimum_height:
                    return node
            if any(node.get("text") in stop_at for node in nodes):
                return None
            if attempt + 1 < limit:
                self.swipe(down_page, detail_scan=detail_scan)
        return None

    @staticmethod
    def confirms_no_detail_download(nodes):
        labels = {value for node in nodes for value in (node.get("text"), node.get("content-desc"))}
        return (
            "一键下载图文" in labels
            and bool({"进入店铺", "同行市场交易须知"} & labels)
            and "下载细节图" not in labels
        )

    def in_purchase_square(self, nodes):
        return self.brand == "GUCCI" and any(
            node.get("bounds") not in (None, "[0,0][0,0]")
            and (node.get("text") in {"求购大厅", "求购广场"}
                 or node.get("resource-id", "").endswith("/tv_purchase_update_time"))
            for node in nodes
        )

    def open_market(self):
        for _ in range(7):
            nodes = self.screen()
            if self.in_purchase_square(nodes):
                self.adb("shell", "input", "keyevent", "4")
                time.sleep(.6)
                continue
            labels = {node.get("text", "") for node in nodes}
            if "同行市场 · 找货源知行情" in labels and "商品搜索" in labels:
                return
            shortcut = next((node for node in nodes if
                             (node.get("text") == "同行市场" and "消息通知" not in labels
                              and "搜索聊天记录" not in labels)
                             or node.get("content-desc") == "奢当家"), None)
            if shortcut is not None:
                self.tap(shortcut, "同行市场" if shortcut.get("text") == "同行市场" else None)
            else:
                self.adb("shell", "input", "keyevent", "4")
                time.sleep(0.6)
        raise RuntimeError("未进入同行市场，请解锁手机并打开奢当家")

    def apply_filters(self):
        category = self.scroll_to("箱包", False, limit=24)
        if category is None:
            raise RuntimeError("未找到箱包分类")
        self.tap(category, "箱包")
        button = None
        for _ in range(4):
            button = next((node for node in self.screen()
                           if re.fullmatch(r"筛选(?:\(\d+\))?", node.get("text", ""))), None)
            if button is not None:
                break
            time.sleep(1)
        if button is None:
            raise RuntimeError("未找到筛选入口")
        self.tap(button, "筛选")
        self.click("品牌", fixed_step="品牌")
        nodes = self.screen()
        brand = next((n for n in nodes if n.get("text") == "品牌"
                      and int(re.findall(r"\d+", n.get("bounds", ""))[0]) > self.width / 4), None)
        if brand is None:
            raise RuntimeError("未找到品牌设置项")
        _, top, _, bottom = map(int, re.findall(r"\d+", brand.get("bounds", "")))
        self.adb("shell", "input", "tap", str(int(self.width * .88)), str((top + bottom) // 2))
        reset = self.find("重置", attempts=3)
        if reset is not None:
            self.tap(reset)
        option = self.search_brand()
        for _ in range(12):
            if option is not None:
                break
            option = self.brand_option(self.screen())
            if option is None:
                self.swipe(True)
        if option is None:
            raise RuntimeError(f"未找到{self.brand}品牌")
        if option.get("checked") != "true" and option.get("selected") != "true":
            self.tap(option)
        self.close_brand_search()
        self.click("确定", attempts=3, fixed_step="品牌确认")
        self.click("确定", attempts=3, fixed_step="筛选确认")
        self.open_market()
        sort = self.scroll_to("更新时间", False, limit=8, minimum_height=50)
        if sort is None:
            raise RuntimeError("回到同行市场后仍找不到更新时间排序")
        self.tap(sort, "更新时间")

    def brand_option(self, nodes):
        return next((node for node in nodes
                     if node.get("class") != "android.widget.EditText"
                     and node.get("bounds") != "[0,0][0,0]"
                     and self.brand_pattern.search(node.get("text", ""))), None)

    def search_brand(self):
        search = next((node for node in self.screen()
                       if node.get("class") == "android.widget.EditText"
                       or node.get("text") == "搜索"), None)
        if search is None:
            return None
        self.tap(search, "品牌搜索")
        previous = ""
        for term in BRAND_SEARCH[self.brand]:
            if previous:
                self.adb("shell", "input", "keyevent", "KEYCODE_MOVE_END", *(
                    ["KEYCODE_DEL"] * len(previous)
                ))
            self.adb("shell", "input", "text", term.replace(" ", "%s"))
            previous = term
            for _ in range(3):
                option = self.brand_option(self.screen())
                if option is not None:
                    return option
                time.sleep(.6)
        self.close_brand_search()
        return None

    def close_brand_search(self):
        back = next((node for node in self.screen()
                     if node.get("resource-id", "").endswith("/tv_search_right")
                     and node.get("text") == "返回"), None)
        if back is not None:
            self.tap(back, "搜索返回")

    def files(self, directory):
        return set(self.adb("shell", "ls", "-1", directory).decode("utf-8").splitlines())

    def screenshot_frame(self):
        from io import BytesIO
        from PIL import Image

        for _ in range(3):
            data = self.adb("exec-out", "screencap", "-p")
            try:
                with Image.open(BytesIO(data)) as image:
                    if image.format == "PNG":
                        return image.convert("RGB")
            except OSError:
                time.sleep(.4)
        raise RuntimeError("手机连续返回了不完整的截图")

    def capture(self, product, first_frame=None):
        product.mkdir(parents=True, exist_ok=True)
        capture = first_frame if first_frame is not None else self.screenshot_frame()
        if self.prefer_fast_capture:
            try:
                self.capture_scrolling(product, capture)
            except RuntimeError:
                self.prefer_fast_capture = False
                self.quick_rewind()
                capture = self.screenshot_frame()
            else:
                self.native_long_capture = False
                return
        if self.native_long_capture is False:
            self.capture_scrolling(product, capture)
            return
        self.adb("shell", "input", "keycombination", "25", "26")
        time.sleep(.65)
        options = {"长截屏", "滚动截屏"}
        option = next((n for n in self.screen()
                       if n.get("text") in options or n.get("content-desc") in options), None)
        self.native_long_capture = option is not None
        if option is None:
            time.sleep(2)
            self.capture_scrolling(product, capture)
            return
        self.tap(option)
        folder = "/sdcard/Pictures/Screenshots"
        before = self.files(folder)
        for _ in range(12):
            nodes = self.screen()
            done = next((n for n in nodes if n.get("text") == "完成"), None)
            if done is not None and any(n.get("text") == "已到达页面底部" for n in nodes):
                self.tap(done)
                break
            if any(n.get("text") == "上下滑动可调节截屏长度" for n in nodes):
                self.swipe(True)
        else:
            raise RuntimeError("系统长截屏未到达页面底部")
        for _ in range(5):
            added = self.files(folder) - before
            if len(added) == 1:
                filename = added.pop()
                self.copy_phone_file(folder, filename, product / f"02-整页截图{Path(filename).suffix}")
                return
            time.sleep(.6)
        raise RuntimeError("未找到刚保存的整页截图")

    def capture_scrolling(self, product, first):
        import numpy as np
        from PIL import Image
        width, height = first.size
        top, bottom = int(height * .11), int(height * .91)

        def sample(image):
            return np.asarray(image.crop((width // 12, top, width * 11 // 12, bottom))
                              .resize((48, (bottom - top) // 4)).convert("L"), dtype=np.int16)

        previous = sample(first)
        strips = [first.crop((0, 0, width, bottom))]
        footer = first.crop((0, bottom, width, height))
        for _ in range(40):
            self.adb("shell", "input", "swipe", str(width // 2), str(int(height * .79)),
                     str(width // 2), str(int(height * .34)), "460")
            time.sleep(.4)
            frame = self.screenshot_frame()
            current = sample(frame)
            if np.abs(previous - current).mean() < 1.2:
                # Recheck once so a delayed frame is not mistaken for the bottom.
                time.sleep(.5)
                frame = self.screenshot_frame()
                current = sample(frame)
                if np.abs(previous - current).mean() < 1.2:
                    break
            scores = [float(np.abs(previous[shift:] - current[:-shift]).mean())
                      for shift in range(1, len(current) * 3 // 4)]
            offset = min(range(len(scores)), key=scores.__getitem__)
            advance = (bottom - top if scores[offset] > 12 else round((offset + 1) * (bottom - top) / len(current)))
            strips.append(frame.crop((0, bottom - advance, width, bottom)))
            previous = current
        else:
            raise RuntimeError("滚动截图未到达页面底部")
        strips.append(footer)
        combined = Image.new("RGB", (width, sum(strip.height for strip in strips)))
        y = 0
        for strip in strips:
            combined.paste(strip, (0, y))
            y += strip.height
        temporary = product / ".scroll-capture.tmp"
        combined.save(temporary, format="JPEG", quality=91)
        temporary.replace(product / "02-整页截图.jpg")

    def photo_references(self, nodes=None):
        nodes = self.screen() if nodes is None else nodes
        toggle = next((node for node in nodes if node.get("text") == "切换九图"), None)
        if toggle is not None:
            self.tap(toggle)
            nodes = self.screen()
        for attempt in range(3):
            tiles = [tuple(map(int, re.findall(r"\d+", node.get("bounds", ""))))
                     for node in nodes if node.get("resource-id", "").endswith("/iv_picture")]
            tiles = [box for box in tiles if len(box) == 4 and box[2] - box[0] > 50
                     and abs((box[2] - box[0]) - (box[3] - box[1])) < 20]
            if len(tiles) >= 2:
                screenshot = self.screenshot_frame()
                return [screenshot.crop(box) for box in sorted(tiles, key=lambda box: (box[1], box[0]))], screenshot
            if attempt < 2:
                time.sleep(.6)
                nodes = self.screen()
        return [], None

    @staticmethod
    def order_photos(references, folder):
        import numpy as np
        from PIL import Image, ImageOps

        photos = sorted(path for path in folder.iterdir() if path.is_file())
        if not references or not photos:
            return []
        size = (40, 40)
        targets = [np.asarray(image.resize(size), dtype=np.float32) for image in references]
        scores = np.full((len(targets), len(photos)), np.inf)
        for column, path in enumerate(photos):
            try:
                with Image.open(path) as original:
                    image = ImageOps.exif_transpose(original).convert("RGB")
                    candidates = [np.asarray(candidate, dtype=np.float32) for candidate in
                                  (ImageOps.fit(image, size), image.resize(size))]
                for row, target in enumerate(targets):
                    scores[row, column] = min(np.abs(target - candidate).mean() for candidate in candidates)
            except OSError:
                continue
        matches = {}
        for _ in range(min(len(targets), len(photos))):
            row, column = np.unravel_index(scores.argmin(), scores.shape)
            if scores[row, column] > 22:
                break
            matches[row] = photos[column].name
            scores[row, :] = np.inf
            scores[:, column] = np.inf
        if 0 not in matches:
            return []
        return [matches[row] for row in sorted(matches)] + [p.name for p in photos if p.name not in matches.values()]

    def copy_phone_file(self, directory, filename, destination):
        remote = shlex.quote(posixpath.join(directory, filename))
        content = self.adb("exec-out", f"cat -- {remote}")
        if not content:
            raise RuntimeError(f"手机图片为空：{filename}")
        destination.write_bytes(content)

    def photo_snapshot(self, marker=None):
        directory = shlex.quote(PHOTO_DIRECTORY)
        if marker is None:
            command = "ls -l --full-time " + directory
        else:
            command = (
                f"for file in {directory}/*; do "
                f'if [ "$file" -nt {shlex.quote(marker)} ] && [ -f "$file" ]; then '
                'ls -l --full-time -- "$file"; fi; done' 
            )
        listing = self.adb("shell", command)
        photos = {}
        for line in listing.decode("utf-8").splitlines():
            fields = line.split(maxsplit=8)
            if len(fields) == 9 and fields[0].startswith("-") and Path(fields[8]).suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
                photos[posixpath.basename(fields[8])] = tuple(fields[4:8])
        return photos

    def download(self, button, destination, timings=None, stage="photos"):
        if destination.is_dir():
            return sum(1 for photo in destination.iterdir() if photo.is_file())
        manifest = destination.with_name("." + destination.name + "-sources.json")
        wait_started = time.monotonic()
        if manifest.is_file():
            names = json.loads(manifest.read_text(encoding="utf-8"))
            if not names:
                raise RuntimeError("下载检查点没有记录图片")
        else:
            names = self.wait_for_download(button, stage)
            temporary_manifest = manifest.with_suffix(".tmp")
            temporary_manifest.write_text(json.dumps(names, ensure_ascii=False), encoding="utf-8")
            temporary_manifest.replace(manifest)
        transfer_started = time.monotonic()
        if timings is not None:
            timings[stage + "_wait"] = round(transfer_started - wait_started, 2)
        with tempfile.TemporaryDirectory(prefix=".transfer-", dir=destination.parent) as temporary:
            transfer = Path(temporary) / "photos"
            transfer.mkdir()
            for index, name in enumerate(names, 1):
                if Path(name).name != name or name in {".", ".."}:
                    raise RuntimeError("手机返回了无效的图片文件名")
                self.copy_phone_file(PHOTO_DIRECTORY, name, transfer / f"{index:02d}{Path(name).suffix}")
            transfer.rename(destination)
        manifest.unlink(missing_ok=True)
        if timings is not None:
            timings[stage + "_transfer"] = round(time.monotonic() - transfer_started, 2)
        return len(names)

    def wait_for_download(self, button, stage):
        if button is None:
            raise DownloadTimeout("当前商品没有可用的下载按钮")
        marker = f"/data/local/tmp/shadowbot-download-{uuid.uuid4().hex}"
        try:
            try:
                self.adb("shell", f"touch {marker}")
            except (RuntimeError, subprocess.TimeoutExpired):
                try:
                    before = self.photo_snapshot()
                except RuntimeError as error:
                    if "No such file or directory" not in str(error):
                        raise DownloadTimeout("读取手机相册失败，已保留本件进度") from error
                    before = {}
                return self.poll_download(button, stage, before)
            return self.poll_download(button, stage, {}, marker)
        finally:
            if self.should_stop is None or not self.should_stop():
                try:
                    self.adb("shell", "rm -f -- " + marker)
                except (RuntimeError, InterruptedError, subprocess.TimeoutExpired):
                    pass

    def poll_download(self, button, stage, before, marker=None):
        self.tap(button)
        previous = {}
        unchanged_since = time.monotonic()
        saw_files = False
        started = unchanged_since
        retried = False
        while time.monotonic() - started < (65 if self.retry_slow_download else 45):
            try:
                added = {name: stamp for name, stamp in self.photo_snapshot(marker).items()
                         if before.get(name) != stamp and int(stamp[0]) > 0}
            except RuntimeError:
                added = {}
            saw_files = saw_files or bool(added)
            now = time.monotonic()
            if added != previous:
                unchanged_since = now
            if added and now - unchanged_since >= 6:
                return sorted(added)
            if not retried and now - started >= 18 and not saw_files:
                retried = True
                label = "下载细节图" if stage == "details" else "一键下载图文"
                retry_button = self.find(label)
                if retry_button is not None:
                    try:
                        latest = self.photo_snapshot(marker)
                    except RuntimeError:
                        latest = None
                    if latest is None or any(before.get(name) != stamp for name, stamp in latest.items()):
                        continue
                    self.progress(f"手机相册还未收到图片，重试{label}")
                    self.tap(retry_button)
            previous = added
            time.sleep(1)
        reason = "相册有新增文件，但未能确认写入稳定" if saw_files else "点下载后相册未出现新增文件"
        raise DownloadTimeout(reason)

    @staticmethod
    def store_from_nodes(nodes):
        labels = [node.get("text") for node in nodes if node.get("text")]
        if "进入店铺" not in labels:
            return ""
        index = labels.index("进入店铺")
        candidates = [label for label in labels[max(0, index - 5):index]
                      if not re.fullmatch(r"[\d.]+|保证金卖家|店铺|已关注|关注|验错买断，终身负责|如何去送检", label)]
        return candidates[-1] if candidates else ""

    def store_name(self):
        if self.visible_store:
            return self.visible_store
        for attempt in range(4):
            name = self.store_from_nodes(self.screen())
            if name:
                return name
            if attempt < 3:
                self.swipe(True)
        return ""

    def quick_rewind(self):
        x = str(self.width // 2)
        for _ in range(2):
            self.adb("shell", "input", "swipe", x, str(round(self.height * .28)),
                     x, str(round(self.height * .85)), "250")
        time.sleep(.55)

    @staticmethod
    def read_price(nodes):
        def bounds(node):
            return tuple(map(int, re.findall(r"\d+", node.get("bounds", ""))))

        for index, node in enumerate(nodes):
            label = node.get("text", "").strip()
            if label == "商品描述":
                break
            inline = re.fullmatch(r"[¥￥]\s*([\d,]+(?:\.\d+)?)", label)
            if inline:
                return inline.group(1)
            if label not in {"¥", "￥"}:
                continue
            box = bounds(node)
            if len(box) != 4 or box[2] <= box[0] or box[3] <= box[1]:
                continue
            for candidate in nodes[index + 1:index + 7]:
                price = candidate.get("text", "").strip()
                other = bounds(candidate)
                if (re.fullmatch(r"[\d,]+(?:\.\d+)?", price) and len(other) == 4
                        and box[2] - 8 <= other[0] <= box[2] + 60
                        and max(box[1], other[1]) < min(box[3], other[3])):
                    return price
        return ""

    @staticmethod
    def sync_listing_fields(nodes):
        labels = {"平台商品ID": "platformProductId", "商品ID": "platformProductId",
                  "来源链接": "sourceUrl", "商品链接": "sourceUrl",
                  "商品描述": "description", "成色": "condition"}
        fields = {}
        for node in nodes:
            label, _, value = node.get("text", "").replace("：", ":", 1).partition(":")
            field = labels.get(label.strip())
            value = value.strip()
            if field == "platformProductId" and not re.fullmatch(r"[\w-]+", value):
                continue
            if field == "sourceUrl" and not value.startswith(("https://", "http://")):
                continue
            if field and value:
                fields[field] = value
        return fields

    def capture_for_archive(self, pending, first_frame):
        if self.sync_queue is None:
            self.capture(pending, first_frame)
            return
        pending.mkdir(parents=True, exist_ok=True)
        short = pending / "01-商品信息.png"
        if not short.exists():
            frame = first_frame if first_frame is not None else self.screenshot_frame()
            temp = short.with_suffix(".tmp")
            frame.save(temp, format="PNG")
            temp.replace(short)
        try:
            self.capture(pending, first_frame)
        except InterruptedError:
            raise
        except (OSError, RuntimeError):
            self.native_long_capture = False
            self.progress("整页截图失败，保留商品信息短截图")

    @staticmethod
    def collection_key(title):
        normalized = " ".join(title.replace("\u200b", "").split()).casefold()
        return hashlib.sha256(normalized.encode()).hexdigest()[:32]

    def skip_download_timeout(self, pending, stage, error, started):
        elapsed = round(time.monotonic() - started, 2)
        record = {"stage": stage, "reason": str(error), "elapsed_seconds": elapsed,
                  "at": datetime.now().isoformat(timespec="seconds")}
        (pending / "download-timeout.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        if self.sync_queue is not None:
            self.sync_queue.report_failure(self.sync_task, str(error), self.sync_product)
        self.progress(f"{stage}超时：{error}；保留进度")
        self.adb("shell", "input", "keyevent", "4")
        labels = {node.get("text") for node in self.screen()}
        if {"同行市场 · 找货源知行情", "商品搜索"} <= labels:
            return
        self.open_market()
        if self.find("筛选") is not None:
            self.apply_filters()

    def tappable_product(self, node):
        bounds = tuple(map(int, re.findall(r"\d+", node.get("bounds", ""))))
        if len(bounds) != 4:
            return False
        left, top, right, bottom = bounds
        return right > left and bottom - top >= 35 and (top + bottom) / 2 < self.height * .88

    @staticmethod
    def updated_today(label, now):
        label = label.strip()
        if re.fullmatch(r"今天(?:\s+\d{1,2}:\d{2})?|刚刚|\d{1,2}:\d{2}", label):
            return True
        relative = re.fullmatch(r"(\d+)\s*(分钟|小时)前", label)
        if relative:
            minutes = int(relative[1]) * (60 if relative[2] == "小时" else 1)
            return (now - timedelta(minutes=minutes)).date() == now.date()
        date = re.fullmatch(r"(?:(\d{4})[-/.年])?(\d{1,2})[-/.月](\d{1,2})日?(?:\s+\d{1,2}:\d{2})?", label)
        return bool(date and (date[1] is None or int(date[1]) == now.year)
                    and int(date[2]) == now.month and int(date[3]) == now.day)

    @classmethod
    def today_titles(cls, nodes, now):
        parents = {child: parent for parent in nodes for child in parent if child.tag == "node"}
        matched = set()
        for node in nodes:
            if not node.get("resource-id", "").endswith("/tv_name"):
                continue
            parent = parents.get(node)
            while parent is not None:
                card_nodes = list(parent.iter("node"))
                titles = [item for item in card_nodes if item.get("resource-id", "").endswith("/tv_name")]
                if len(titles) != 1:
                    break
                dates = [item.get("text", "") for item in card_nodes
                         if item.get("resource-id", "").endswith("/tv_date")]
                if dates:
                    if len(dates) == 1 and cls.updated_today(dates[0], now):
                        matched.add(node)
                    break
                parent = parents.get(parent)
        return matched

    def unfinished_product(self, group):
        if self.sync_task is None:
            return None
        for path in sorted(group.glob(".pending-*/product.json"), key=lambda item: item.stat().st_mtime, reverse=True):
            if (path.parent / "download-timeout.json").is_file():
                continue
            try:
                metadata = json.loads(path.read_text(encoding="utf-8"))
                key = metadata.get("collection_key")
                if (metadata.get("taskId") == self.sync_task and isinstance(key, str)
                        and re.fullmatch(r"[0-9a-f]{32}", key)):
                    return metadata
            except (OSError, ValueError):
                continue
        return None

    def run(self, limit, resume_market=False, today_only=False, completed_before=0):
        self.completed = completed_before
        if limit and completed_before >= limit:
            return f"已采集 {completed_before} 件，达到任务目标"
        size = re.findall(rb"(\d+)x(\d+)", self.adb("shell", "wm", "size"))
        if size:
            self.width, self.height = map(int, size[-1])
        self.progress("定位当前采集页面")
        group = self.output / "箱包" / self.brand
        unfinished = self.unfinished_product(group)
        unfinished_key = unfinished["collection_key"] if unfinished else None
        if today_only:
            resume_market = False
        initial_nodes = self.screen() if resume_market or unfinished else []
        current = next((node for node in initial_nodes
                        if self.brand_pattern.search(node.get("text", ""))
                        and (not unfinished_key or self.collection_key(node.get("text", "")) == unfinished_key
                             or node.get("text", "") == unfinished.get("title"))
                        and len(node.get("text", "")) > 15), None)
        if not any(node.get("text") == "商品详情" for node in initial_nodes):
            current = None
        if current is None:
            self.open_market()
            if resume_market:
                self.progress("从当前列表查找下一件")
            else:
                self.progress("筛选品牌并按更新时间排序")
                self.apply_filters()
        seen = set()
        for record in group.glob("*/product.json"):
            if record.parent.name.startswith("."):
                continue
            try:
                key = json.loads(record.read_text(encoding="utf-8")).get("collection_key")
            except (OSError, ValueError):
                continue
            if key:
                seen.add(key)
        collected = completed_before
        misses = 0
        while not limit or collected < limit:
            resume_detail = current is not None
            nodes = initial_nodes if resume_detail else self.screen()
            if self.in_purchase_square(nodes):
                self.adb("shell", "input", "keyevent", "4")
                self.open_market()
                current, initial_nodes = None, []
                continue
            today_items = self.today_titles(nodes, datetime.now()) if today_only else None
            candidate = current if resume_detail else next((n for n in nodes if (title := n.get("text", ""))
                              and self.brand_pattern.search(title)
                              and len(title) > 15 and self.tappable_product(n)
                              and (unfinished_key is None or self.collection_key(title) == unfinished_key)
                              and (unfinished_key is not None or today_items is None or n in today_items)
                              and self.collection_key(title) not in seen
                              and not re.search("二奢入行|求购", title)), None)
            if candidate is None:
                misses += 1
                if misses >= 8:
                    if unfinished_key:
                        self.progress("暂未找到原商品，保留待补查记录并继续原任务")
                        unfinished_key = None
                        if self.scroll_to("箱包", False, limit=24) is None:
                            raise RuntimeError("原商品待补查，无法返回商品列表顶部")
                        misses = 0
                        continue
                    if limit:
                        if today_only:
                            return f"今日可采商品已扫完，已采集 {collected} 件"
                        raise RuntimeError(f"已采集 {collected} 件，未找到更多可采集商品")
                    self.progress("等待今日更新商品，15 秒后继续扫描" if today_only else "等待新商品，15 秒后继续扫描")
                    for _ in range(15):
                        if self.should_stop is not None and self.should_stop():
                            raise InterruptedError("用户已停止采集")
                        time.sleep(1)
                    if self.scroll_to("箱包", False, limit=24) is None:
                        raise RuntimeError("无法回到商品列表顶部")
                    misses = 0
                    self.progress("查找下一件商品")
                else:
                    self.swipe(True)
                continue
            misses = 0
            current = None
            title = candidate.get("text")
            key = unfinished_key or self.collection_key(title)
            if key in seen:
                self.adb("shell", "input", "keyevent", "4")
                self.open_market()
                continue
            seen.add(key)
            self.visible_store = ""
            self.sync_product = None
            product_started = time.monotonic()
            timings = {}
            self.progress("等待商品详情")
            if not resume_detail:
                self.tap(candidate)
            for attempt in range(5):
                detail_nodes = initial_nodes if resume_detail and attempt == 0 else self.screen()
                labels = [n.get("text", "") for n in detail_nodes if n.get("text")]
                if self.in_purchase_square(detail_nodes) or "商品详情" in labels or any(
                        "求购价" in s or "二奢入行" in s for s in labels):
                    break
                time.sleep(1)
            prohibited = self.in_purchase_square(detail_nodes) or any(
                "求购价" in s or "二奢入行" in s for s in labels
            )
            if "商品详情" not in labels and not prohibited:
                raise RuntimeError("等待商品详情超时，可重新开始采集")
            if prohibited:
                if unfinished_key:
                    raise RuntimeError("中断时的商品已无法打开，断点仍保留")
                self.adb("shell", "input", "keyevent", "4")
                self.open_market()
                if self.find("筛选") is not None:
                    self.apply_filters()
                continue
            stem = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            title_part = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", title)
            title_part = " ".join(title_part.replace("\u200b", "").split())[:75].rstrip(". ")
            group = self.output / "箱包" / self.brand
            product = group / f"{stem} {title_part or '商品'}"
            pending = group / f".pending-{key}"
            self.visible_store = self.store_from_nodes(detail_nodes)
            price = self.read_price(detail_nodes)
            metadata_path = pending / "product.json"
            if self.sync_queue is not None:
                from ai_shadowbot.luxlist_sync import product_id, save_metadata

                pending.mkdir(parents=True, exist_ok=True)
                metadata = json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.is_file() else {
                    "title": title_part, "price": price, "collection_key": key,
                }
                for field, value in self.sync_listing_fields(detail_nodes).items():
                    metadata.setdefault(field, value)
                if price:
                    metadata.setdefault("currency", "CNY")
                self.sync_product = product_id(metadata)
                metadata.update(taskId=self.sync_task, sourceProductId=self.sync_product)
                save_metadata(metadata_path, metadata)
                self.sync_queue.recognize(self.sync_task, metadata)
            timings["open"] = round(time.monotonic() - product_started, 2)
            stage_started = time.monotonic()
            self.progress("读取手机九宫格顺序")
            visible_actions = any(node.get("text") in {"切换九图", "切换单图"} for node in detail_nodes)
            if not visible_actions:
                self.scroll_to("一键下载图文", False, minimum_height=80)
            references, first_frame = self.photo_references(detail_nodes if visible_actions else None)
            timings["photo_order_reference"] = round(time.monotonic() - stage_started, 2)
            stage_started = time.monotonic()
            self.progress("保存商品信息与整页截图")
            captured_now = not any(pending.glob("02-整页截图.*"))
            if captured_now:
                self.capture_for_archive(pending, first_frame)
            timings["long_capture"] = round(time.monotonic() - stage_started, 2)
            metadata_path = pending / "product.json"
            if not metadata_path.exists():
                metadata = {"title": title_part, "price": price, "collection_key": key}
                metadata_path.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
            stage_started = time.monotonic()
            self.progress("等待图文下载完成")
            main_folder = pending / "03-图文"
            if captured_now and self.native_long_capture is False and not main_folder.is_dir():
                self.quick_rewind()
            main_saved = main_folder.is_dir() or main_folder.with_name(".03-图文-sources.json").is_file()
            button = None if main_saved else self.scroll_to(
                "一键下载图文", False, minimum_height=self.height // 30)
            if button is None and not main_saved:
                raise RuntimeError("未找到一键下载图文")
            timings["find_main_button"] = round(time.monotonic() - stage_started, 2)
            try:
                main = self.download(button, main_folder, timings, "main")
            except DownloadTimeout as error:
                if unfinished_key:
                    raise
                self.skip_download_timeout(pending, "图文下载", error, stage_started)
                continue
            stage_started = time.monotonic()
            order = self.order_photos(references, main_folder)
            timings["match_photos"] = round(time.monotonic() - stage_started, 2)
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            if order:
                metadata["photo_order"] = order
            self.progress("检查并下载细节图")
            stage_started = time.monotonic()
            detail_folder = pending / "04-细节图"
            details_saved = detail_folder.is_dir() or detail_folder.with_name(".04-细节图-sources.json").is_file()
            no_detail_download = self.confirms_no_detail_download(detail_nodes)
            detail_button = None if details_saved or no_detail_download else self.scroll_to(
                "下载细节图", True, 5, minimum_height=self.height // 65,
                stop_at=("进入店铺", "同行市场交易须知"), detail_scan=True)
            timings["find_detail_button"] = round(time.monotonic() - stage_started, 2)
            try:
                details = self.download(detail_button, detail_folder, timings, "details") if detail_button is not None or details_saved else 0
            except DownloadTimeout as error:
                if unfinished_key:
                    raise
                self.skip_download_timeout(pending, "细节图下载", error, stage_started)
                continue
            stage_started = time.monotonic()
            if not metadata.get("store"):
                if self.visible_store:
                    metadata["store"] = self.visible_store
                else:
                    self.progress("读取店铺名称")
                    metadata["store"] = self.store_name()
            timings["store"] = round(time.monotonic() - stage_started, 2)
            timings["total"] = round(time.monotonic() - product_started, 2)
            (pending / "download-timeout.json").unlink(missing_ok=True)
            metadata["timings_seconds"] = timings
            metadata_path.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
            self.progress("归档商品")
            if self.sync_queue is not None:
                self.sync_queue.stage_archive(pending, product, self.brand, metadata)
            else:
                pending.rename(product)
                try:
                    flatten_photos(product.resolve())
                except OSError:
                    self.progress("部分图片仍在原来的子目录，已保留")
            unfinished_key = None
            collected += 1
            self.completed = collected
            self.progress("返回列表，查找下一件")
            summary = f"已采集 {collected} 件。最近一次：{stem} 图文 {main} 张、细节图 {details} 张"
            self.adb("shell", "input", "keyevent", "4")
            if collected == limit:
                break
            self.open_market()
            if self.find("筛选") is not None:
                self.apply_filters()
        return summary



