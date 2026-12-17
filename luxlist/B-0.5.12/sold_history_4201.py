"""Backfill sold history from the authorized 4201 phone and post each confirmed item."""
import base64
import datetime as dt
import hashlib
import io
import json
import re
import time
import urllib.request
import xml.etree.ElementTree as ET

from PIL import Image


BRANDS = ("Hermes", "Chanel", "Louis Vuitton", "Dior", "Fendi", "Miu Miu",
          "Balenciaga", "Bvlgari", "Bottega Veneta", "Gucci")
ENDPOINT = "https://gpt.example.invalid/next/api/miner-ingest/v2/sold-observations"
SOLD = ("已售罄", "已售出")
OTHER = ("已下架", "商品已下架")
CUTOFF = dt.date(2026, 12, 5)
SERIAL = "REDACTED_DEVICE_9"
COMPUTER = "REDACTED_DEVICE_8"


def send(record, token):
    request = urllib.request.Request(ENDPOINT, json.dumps(record, ensure_ascii=False).encode(), {
        "Authorization": "Bearer " + token,
        "X-Collector-Device": COMPUTER,
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(request, timeout=30) as response:
        if json.load(response).get("accepted") is not True:
            raise RuntimeError("ERP 未确认接收")


def text(view, label):
    return next((node for node in view.iter("node") if node.get("text") == label), None)


def resource(view, name):
    return next((node for node in view.iter("node")
                 if node.get("resource-id", "").endswith("/" + name)), None)


def bounds(node):
    values = tuple(map(int, re.findall(r"\d+", node.get("bounds", ""))))
    return values if len(values) == 4 else (0, 0, 0, 0)


def edit(view):
    return next((node for node in view.iter("node") if node.get("class", "").endswith("EditText")), None)


def history(view):
    tab = text(view, "历史商品")
    return tab is not None and tab.get("selected") == "true"


def search_entry(view):
    return resource(view, "vm_search_content")


def history_picker(view):
    control = resource(view, "tv_serach_type")
    return control if control is not None and control.get("text") != "历史商品" else None


def cards(view):
    parents = {child: parent for parent in view.iter() for child in parent}
    rows = []
    for title in view.iter("node"):
        if not title.get("text") or not title.get("resource-id", "").endswith("/tv_name"):
            continue
        parent = parents[title]
        date = resource(parent, "tv_date")
        if date is None or bounds(date)[3] - bounds(date)[1] < 8:
            continue
        if not date.get("text"):
            continue
        match = re.fullmatch(r"(?:(20\d\d)-)?(\d{1,2})-(\d{1,2})", date.get("text"))
        if not match:
            raise ValueError("无法核实历史商品卡片日期")
        stamp = dt.date(int(match[1] or CUTOFF.year), int(match[2]), int(match[3]))
        price = resource(parent, "tv_price")
        image = resource(parent, "riv_goods")
        target = image if image is not None and bounds(image)[3] - bounds(image)[1] > 55 else title
        rows.append((stamp, title.get("text"), price.get("text", "") if price is not None else "",
                     target, bounds(date)[1], bounds(title)[0]))
    return sorted(rows, key=lambda row:(round(row[4]/8), row[5]))


def collect(worker, directory, token):
    tap = worker.tap
    directory.mkdir(parents=True, exist_ok=True)

    def adb(*args):
        return worker.adb(*map(str,args))

    def screen():
        remote = "/sdcard/luxlist4201.xml"
        for _ in range(3):
            try:
                report = adb("shell", "uiautomator", "dump", remote)
                if b"dumped to" in report:
                    return ET.fromstring(adb("exec-out", "cat", remote))
            except (ET.ParseError, RuntimeError):
                pass
            time.sleep(.5)
        raise RuntimeError("无法读取 4201 当前页面")

    def note(message):
        with (directory / "progress.log").open("a", encoding="utf-8") as output:
            print(dt.datetime.now().isoformat(timespec="seconds"), message, file=output)
        worker.progress(message)

    def shot():
        return Image.open(io.BytesIO(adb("exec-out", "screencap", "-p"))).convert("RGB")

    def descending(sort):
        x, y, right, bottom = bounds(sort)
        mid = (y+bottom)//2
        frame = shot()
        def highlighted(top, end):
            area = frame.crop((x+(right-x)*82//100, top, right-8, end))
            return sum(r>120 and r>g*1.08 and b<g*.87 for r,g,b in area.getdata())
        up, down = highlighted(mid-13, mid), highlighted(mid, mid+14)
        return down>=5 and down>up*1.35

    def back():
        adb("shell", "input", "keyevent", 4)
        time.sleep(.5)

    def search(brand):
        found_results = False
        for _ in range(8):
            view = screen()
            if search_entry(view) is not None:
                picker = history_picker(view)
                if picker is not None:
                    tap(picker)
                    option = text(screen(),"历史商品")
                    if option is None:
                        raise RuntimeError("历史商品搜索类型未出现")
                    tap(option)
                    continue
                tap(search_entry(view))
                continue
            field = edit(view)
            if field is not None:
                if field.get("text", "").casefold() != brand.casefold() or text(view,"更新时间") is None:
                    if not history(view) and text(view,"历史商品") is not None:
                        tap(text(view,"历史商品"))
                        view = screen()
                    saved = text(view,brand) if text(view,"更新时间") is None else None
                    if saved is not None and saved is not field and not saved.get("class","").endswith("EditText"):
                        tap(saved)
                    else:
                        field = edit(view)
                        if field is None:
                            continue
                        tap(field)
                        adb("shell", "input", "keyevent", 123, *([67] * 50))
                        adb("shell", "input", "text", brand.replace(" ", "%s"))
                        current = screen()
                        submit = text(current, "搜索")
                        if submit is not None:
                            tap(submit)
                        else:
                            adb("shell", "input", "keyevent", 66)
                for _ in range(4):
                    view = screen()
                    field = edit(view)
                    tab = text(view, "历史商品")
                    if field is not None and field.get("text", "").casefold() == brand.casefold() and tab is not None:
                        if not history(view):
                            tap(tab)
                        for _ in range(4):
                            view = screen()
                            sort = text(view, "更新时间")
                            if history(view) and sort is not None:
                                found_results = True
                                if descending(sort):
                                    return view
                                tap(sort)
                            time.sleep(.5)
                        break
                    time.sleep(.5)
                break
            worker.open_market()
        raise RuntimeError("历史商品已打开，但未核实更新时间降序" if found_results else "未进入该品牌的历史商品结果页")

    def flush(staged):
        try:
            send(json.loads(staged.read_text(encoding="utf-8")), token)
        except (OSError, RuntimeError) as error:
            note(f"待重试 {staged.stem} {getattr(error, 'code', type(error).__name__)}")
            return
        staged.replace(staged.with_suffix(".sent"))

    for staged in directory.glob("*.json"):
        flush(staged)
    for brand in BRANDS:
        complete = directory / (brand + ".complete")
        if complete.exists():
            continue
        try:
            view = search(brand)
            note(brand + " 已核实降序")
            visited, gaps = set(), set()
            last = dt.date.today()
            previous = None
            repeats = 0
            for _ in range(1200):
                visible = cards(view) if history(view) else []
                if not visible:
                    raise RuntimeError("没有可核对日期的历史商品卡片")
                keys = [item[:3] for item in visible]
                repeats = repeats + 1 if keys == previous else 0
                if repeats >= 4:
                    raise RuntimeError("列表停止推进，尚未核实日期边界")
                previous = keys
                if keys != sorted(keys, key=lambda key:key[0], reverse=True):
                    raise RuntimeError("看到日期乱序")
                if all(key[0] < CUTOFF for key in keys):
                    if gaps:
                        raise RuntimeError(f"已过日期边界，仍有 {len(gaps)} 件未核实")
                    complete.write_text("已越过 2026-12-05", encoding="utf-8")
                    note(brand + " 已采过 12 月 5 日边界")
                    break
                for key in keys:
                    stamp, title, price = key
                    if stamp < CUTOFF or key in visited:
                        continue
                    if stamp > last:
                        raise RuntimeError("跨页日期乱序")
                    last = stamp
                    visited.add(key)
                    identifier = hashlib.sha256(repr((brand, *key)).encode()).hexdigest()
                    staged = directory / (identifier + ".json")
                    if staged.with_suffix(".sent").exists():
                        continue
                    if staged.exists():
                        flush(staged)
                        continue
                    live = screen()
                    current = next((item for item in cards(live) if item[:3] == key), None) if history(live) else None
                    if current is None:
                        gaps.add(key)
                        continue
                    x, y, right, bottom = bounds(current[3])
                    frame = shot()
                    crop = frame.crop((x, max(0, y), right, min(frame.height, bottom)))
                    tap(current[3])
                    detail = screen()
                    for _ in range(2):
                        if text(detail, "商品详情") is not None:
                            break
                        time.sleep(.5)
                        detail = screen()
                    if text(detail, "商品详情") is None:
                        gaps.add(key)
                        if not history(detail):
                            back()
                        note(f"{brand} {stamp} 商品详情未打开")
                        continue
                    status = next((label for label in (*SOLD, *OTHER) if text(detail, label) is not None), None)
                    if status in SOLD:
                        amount = re.search(r"[0-9][0-9,]*(?:\.[0-9]+)?", price)
                        record = dict(brand=brand, date=stamp.isoformat(), title=title, status=status,
                                      price=float(amount[0].replace(",", "")) if amount else None)
                        labels = [node.get("text", "") for node in detail.iter("node")]
                        official = re.search(r"(?:平台商品ID|商品ID|商品编号)\s*[:：]?\s*([A-Za-z0-9_-]{5,120})\b",
                                             "\n".join(labels), re.IGNORECASE)
                        if official:
                            record["sourceProductId"] = official[1]
                        if current[3].get("resource-id", "").endswith("/riv_goods") and crop.width >= 120 and crop.height >= 120:
                            crop.thumbnail((650, 650))
                            buffer = io.BytesIO()
                            crop.save(buffer, format="JPEG", quality=80)
                            record["screenshot"] = base64.b64encode(buffer.getvalue()).decode()
                        else:
                            gaps.add(key)
                            note(f"{brand} {stamp} 未取得完整主图截图")
                            back()
                            continue
                        temporary = staged.with_suffix(".tmp")
                        temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
                        temporary.replace(staged)
                        flush(staged)
                    elif status not in OTHER:
                        gaps.add(key)
                    back()
                frame = shot()
                adb("shell", "input", "swipe", frame.width//2, int(frame.height*.79),
                    frame.width//2, int(frame.height*.51), 550)
                time.sleep(.6)
                view = screen()
            else:
                raise RuntimeError("达到分页上限，尚未核实日期边界")
        except InterruptedError:
            raise
        except (RuntimeError, OSError, ValueError) as error:
            note(f"{brand} 待续采 {error}")
    for staged in directory.glob("*.json"):
        flush(staged)
    covered = len(list(directory.glob("*.complete")))
    pending = len(list(directory.glob("*.json")))
    note(f"完成日期边界核查的品牌 {covered}/{len(BRANDS)}，待回传 {pending} 件")
    return covered == len(BRANDS) and pending == 0


