"""Backfill sold history from the authorized 4201 phone and post each confirmed item."""
import base64
import datetime as dt
import hashlib
import io
import json
import re
import subprocess
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET

from PIL import Image
from pathlib import Path


BRANDS = {
    "箱包": ("Hermes", "Chanel", "Louis Vuitton", "Dior", "Fendi", "Miu Miu", "Balenciaga",
            "Bottega Veneta", "Gucci", "Celine", "Loewe", "Prada", "Goyard", "Saint Laurent",
            "Givenchy", "Burberry", "Moynat", "Delvaux", "Valextra", "Bvlgari"),
    "珠宝": ("Cartier", "Van Cleef", "Tiffany", "Bvlgari", "Chopard", "Chaumet", "Piaget",
            "Boucheron", "Dior", "Chanel", "Hermes", "Louis Vuitton", "Mikimoto", "Tasaki",
            "Harry Winston", "Graff", "Fred", "Pomellato", "Messika"),
}
BRAND_ALIASES = {
    "Hermes": ("hermes", "爱马仕", "愛馬仕"), "Chanel": ("chanel", "香奈儿", "香奈兒"),
    "Louis Vuitton": ("louis vuitton", "路易威登", "lv"), "Dior": ("dior", "迪奥", "迪奧"),
    "Bvlgari": ("bvlgari", "bulgari", "宝格丽", "寶格麗"), "Cartier": ("cartier", "卡地亚", "卡地亞"),
    "Van Cleef": ("van cleef", "vca", "梵克雅宝", "梵克雅寶"), "Tiffany": ("tiffany", "蒂芙尼"),
}
ENDPOINT = "https://gpt.example.invalid/next/api/miner-ingest/v2/sold-observations"
SOLD = ("已售罄", "已售出")
OTHER = ("已下架", "商品已下架")
SERIAL = "REDACTED_PHONE_SERIAL"
COMPUTER = "REDACTED_COMPUTER"
BEIJING = dt.timezone(dt.timedelta(hours=8))
END_MARKERS = ("没有更多了", "已经到底了", "已到底", "暂无商品", "暂无相关商品", "没有找到相关商品")
PRODUCT_ID = re.compile(r"(?:平台商品ID|商品ID|商品编号)\s*[:：]\s*([A-Za-z0-9_-]{5,120})\b", re.IGNORECASE)


def image_status(crops):
    if not crops:
        return {}
    with tempfile.TemporaryDirectory(prefix="luxlist-sold-") as folder:
        for index, crop in crops.items():
            w, h = crop.size
            center = crop.crop((w//6, h//6, w*5//6, h*5//6))
            center.thumbnail((650, 650))
            for angle in (0, -25, -35):
                center.rotate(angle, expand=True, fillcolor="black").save(Path(folder) / f"{index}_{angle}.png")
        result = subprocess.run([str(Path(__file__).with_name("SoldCardOcr.exe")), folder],
                                capture_output=True, encoding="utf-8", errors="replace", timeout=25,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError("无法识别列表主图售罄标记，请检查采集电脑的中文图像识别")
    labels = {}
    for variant, content in json.loads(result.stdout).items():
        words = re.sub(r"\s+", "", content)
        # Require a status from the mark itself and prefer a delisting mark if variants disagree.
        status = next((value for value in (*OTHER, *SOLD) if value in words), None)
        if status:
            index = int(variant.split("_", 1)[0])
            if index not in labels or status in OTHER:
                labels[index] = status
    return labels


def beijing_today():
    return dt.datetime.now(BEIJING).date()


def result_brand(title, fallback=None):
    plain = title.casefold().replace("è", "e")
    for brand in dict.fromkeys(name for names in BRANDS.values() for name in names):
        for alias in BRAND_ALIASES.get(brand, (brand.casefold(),)):
            if re.search(r"(?<![a-z])" + re.escape(alias) + r"(?![a-z])", plain):
                return brand
    return fallback or "品牌待识别"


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


def cards(view, latest=None, overlap=None):
    latest = latest or beijing_today()
    overlap = overlap or {}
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
        price = resource(parent, "tv_price")
        image = resource(parent, "riv_goods")
        target = image if image is not None and bounds(image)[3] - bounds(image)[1] > 55 else title
        labels = [node.get(key, "") for node in parent.iter("node") for key in ("text", "content-desc") if node is not title]
        status = next((value for value in (*OTHER, *SOLD) if value in labels), None)
        official = PRODUCT_ID.search("\n".join(labels))
        rows.append((match.groups(), title.get("text"), price.get("text", "") if price is not None else "",
                     target, bounds(date)[1], bounds(title)[0], status, official[1] if official else None))
    result = []
    for (year, month, day), title, price, target, top, left, status, product_id in sorted(
            rows, key=lambda row:(round(row[4]/8),row[5])):
        month, day = int(month), int(day)
        stamp = dt.date(int(year), month, day) if year else overlap.get((month,day,title,price))
        if stamp is None:
            if (month,day) > (latest.month,latest.day) and not (latest.month<=3 and month>=10):
                raise ValueError("历史列表日期乱序或年份无法核实")
            for candidate in range(latest.year, latest.year-5, -1):
                try:
                    date = dt.date(candidate, month, day)
                except ValueError:
                    continue
                if date <= latest:
                    stamp = date
                    break
        if stamp is None:
            raise ValueError("无法核实历史商品日期所属年份")
        result.append((stamp,title,price,target,top,left,status,product_id))
        latest = min(latest,stamp)
    return result


def write_checkpoint(file, data):
    pending = file.with_suffix(".tmp")
    pending.write_text(json.dumps(data,ensure_ascii=False),encoding="utf-8")
    pending.replace(file)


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

    def selected_category(view, category):
        parents = {child: parent for parent in view.iter() for child in parent}
        node = text(view, category)
        if node is None:
            return False
        parent = parents.get(node)
        if parent is not None and any(text(parent,other) is not None for other in BRANDS if other != category):
            parent = None
        for candidate in (node,parent):
            if candidate is not None and any(candidate.get(key) == "true" for key in ("selected","checked")):
                return True
        x, y, right, bottom = bounds(node)
        if right <= x or bottom <= y:
            return False
        frame = shot()
        underline = frame.crop((x, max(y,bottom-4), right, min(frame.height,bottom+7)))
        return sum(r>140 and .65*r<g<.92*r and b<.78*g for r,g,b in underline.getdata()) >= max(12,(right-x)//2)

    def search(brand, category):
        def correct_keyword(value):
            value = value.strip().casefold()
            if not brand:
                return value in ("","搜索","搜索商品","请输入商品名称")
            return value in BRAND_ALIASES.get(brand,(brand.casefold(),))

        last_state = "未找到搜索框"
        submissions = 0
        submitted_keyword = False
        history_requested = False
        for step in range(24):
            view = screen()
            tab = text(view,"历史商品")
            field = edit(view)
            entry = search_entry(view)
            sort = text(view,"更新时间")
            keyword = field if field is not None else entry
            keyword_text = [node.get("text","") for node in keyword.iter("node") if node.get("text")] if keyword is not None else []
            matched = (any(correct_keyword(value) for value in keyword_text) if brand else
                       keyword is not None and all(correct_keyword(value) for value in keyword_text))
            if not matched and field is None and brand and sort is not None:
                matched = any(correct_keyword(node.get("text","")) and bounds(node)[1]<bounds(sort)[1]
                    for node in view.iter("node"))
            if tab is not None and (matched or submitted_keyword and field is None) and (
                    sort is not None or submitted_keyword):
                if not history(view):
                    last_state = "等待历史商品标签切换"
                    if sort is not None or not history_requested:
                        tap(tab)
                        history_requested = True
                        time.sleep(.65)
                        continue
                elif sort is None:
                    category_tab = text(view,category)
                    if (brand and matched and category_tab is not None and selected_category(view,category)
                            and any(text(view,label) is not None for label in END_MARKERS)):
                        return view
                    if field is None:
                        last_state = "历史标签已选中，等待结果与更新时间"
                        time.sleep(.75)
                        continue
                if history(view) and sort is not None:
                    category_tab = text(view,category)
                    if category_tab is None:
                        raise RuntimeError("历史商品已打开，缺少"+category+"分类")
                    if not selected_category(view,category):
                        last_state = "等待核实 "+category+" 分类已选中"
                        tap(category_tab)
                        time.sleep(.4)
                        continue
                    if descending(sort):
                        if brand or cards(view) or any(text(view,label) is not None for label in END_MARKERS):
                            return view
                        raise RuntimeError("分类已选中，空关键词没有返回历史商品")
                    last_state = "等待核实更新时间降序"
                    tap(sort)
                    time.sleep(.55)
                    continue
            if text(view,"商品详情") is not None:
                back()
                continue
            picker = history_picker(view)
            if picker is not None and field is None and sort is None:
                tap(picker)
                option = text(screen(),"历史商品")
                if option is not None:
                    tap(option)
                    continue
            if field is not None:
                if submissions>=3:
                    raise RuntimeError("搜索结果未核实 · 输入框"+("已匹配" if matched else "未匹配")+
                        " · 历史标签"+("可见" if tab is not None else "未显示")+
                        " · 更新时间"+("可见" if sort is not None else "未显示"))
                last_state = "等待已提交的历史商品搜索"
                if not matched:
                    tap(field)
                    adb("shell", "input", "keyevent", 123, *([67] * 50))
                    if brand:
                        adb("shell", "input", "text", brand.replace(" ", "%s"))
                edited = screen()
                entered = edit(edited)
                if entered is None or not correct_keyword(entered.get("text","")):
                    submissions += 1
                    time.sleep(.4)
                    continue
                submit = next((node for node in edited.iter("node") if node is not entered and
                               (node.get("text") == "搜索" or node.get("content-desc") == "搜索")
                               and bounds(node)[0] >= bounds(entered)[0] and bounds(node)[2] > bounds(entered)[0]
                               and abs(bounds(node)[1]-bounds(entered)[1]) <= 48), None)
                if submit is not None and submissions != 1:
                    tap(submit)
                else:
                    adb("shell", "input", "keyevent", 66)
                submitted_keyword = True
                history_requested = False
                submissions += 1
                time.sleep(1.4)
            elif entry is not None:
                last_state = "等待搜索输入框"
                tap(entry)
            elif any(text(view,label) is not None for label in ("请登录","手机号登录","微信登录")):
                raise RuntimeError("奢当家需要恢复登录")
            elif step==0 or step%4==0:
                worker.open_market()
            else:
                time.sleep(.4)
        raise RuntimeError(last_state)

    def flush(staged):
        try:
            send(json.loads(staged.read_text(encoding="utf-8")), token)
        except (OSError, RuntimeError) as error:
            note(f"待重试 {staged.stem} {getattr(error, 'code', type(error).__name__)}")
            return False
        staged.replace(staged.with_suffix(".sent"))
        return True

    state_dir = directory / "checkpoints"
    state_dir.mkdir(exist_ok=True)
    state_file = state_dir / "coverage.json"
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
    day = beijing_today()
    for staged in directory.glob("*.json"):
        flush(staged)

    def scan(category, brand, phase, first_view=None):
        name = category + " · " + (brand or "全部品牌")
        checkpoint = state.setdefault(category + ":" + brand, {})
        if phase == "新增" and checkpoint.get("daily") == day.isoformat():
            return True
        if phase == "历史" and checkpoint.get("complete"):
            return True
        newest_floor = dt.date.fromisoformat(checkpoint.get("daily") or day.isoformat())
        if phase == "历史" and checkpoint.get("daily") != day.isoformat():
            return False
        ceiling = min(dt.date.fromisoformat(checkpoint.get("older") or newest_floor.isoformat()), newest_floor)
        try:
            view = first_view if first_view is not None else search(brand, category)
            note(phase + " · " + name + " 已核实降序")
            visited, gaps = set(), set()
            overlap = {}
            latest = day
            previous = None
            repeats = 0
            for _ in range(12000):
                if beijing_today() != day:
                    return False
                visible = cards(view,latest,overlap) if history(view) else []
                ended = history(view) and any(text(view,label) is not None for label in END_MARKERS)
                if not visible:
                    if ended and not gaps:
                        break
                    raise RuntimeError("没有可核对日期的历史商品卡片")
                keys = [item[:3] for item in visible]
                overlap = {(stamp.month,stamp.day,title,price):stamp for stamp,title,price in keys}
                latest = min(latest,keys[-1][0])
                repeats = repeats + 1 if keys == previous else 0
                if repeats >= 4:
                    raise RuntimeError("列表停止推进，尚未核实日期边界")
                previous = keys
                if keys != sorted(keys, key=lambda key:key[0], reverse=True):
                    raise RuntimeError("看到日期乱序")
                if phase == "新增" and all(key[0] < newest_floor for key in keys):
                    if gaps:
                        raise RuntimeError(f"已过日期边界，仍有 {len(gaps)} 件未核实")
                    break
                frame = shot()
                batch = []
                crops = {}
                for card in visible:
                    key = card[:3]
                    stamp, title, price = key
                    if (phase == "新增" and stamp < newest_floor) or (phase == "历史" and stamp > ceiling) or key in visited:
                        continue
                    actual_brand = result_brand(title,brand)
                    identifier = hashlib.sha256(repr((actual_brand, *key)).encode()).hexdigest()
                    staged = directory / (identifier + ".json")
                    ignored = staged.with_suffix(".ignored")
                    if staged.with_suffix(".sent").exists() or ignored.exists():
                        visited.add(key)
                        continue
                    if staged.exists():
                        flush(staged)
                        visited.add(key)
                        continue
                    image, status, product_id = card[3], card[6], card[7]
                    if status in OTHER:
                        ignored.touch()
                        visited.add(key)
                        gaps.discard(key)
                        continue
                    x, y, right, bottom = bounds(image)
                    if (not image.get("resource-id", "").endswith("/riv_goods")
                            or not (0 <= x < right <= frame.width and 0 <= y < bottom <= frame.height)
                            or min(right-x, bottom-y) < 120 or (bottom-y) < (right-x)*.8):
                        gaps.add(key)
                        continue
                    crop = frame.crop((x, y, right, bottom))
                    if status is None:
                        crops[len(batch)] = crop
                    batch.append((key, actual_brand, staged, crop, status, product_id))
                recognized = image_status(crops)
                sent = 0
                for index, (key, actual_brand, staged, crop, status, product_id) in enumerate(batch):
                    stamp, title, price = key
                    status = status or recognized.get(index)
                    if status is None:
                        gaps.add(key)
                        continue
                    visited.add(key)
                    gaps.discard(key)
                    if status in SOLD:
                        amount = re.search(r"[0-9][0-9,]*(?:\.[0-9]+)?", price)
                        record = dict(brand=actual_brand, date=stamp.isoformat(), title=title, status=status,
                                      price=float(amount[0].replace(",", "")) if amount else None)
                        if product_id:
                            record["sourceProductId"] = product_id
                        crop.thumbnail((650, 650))
                        buffer = io.BytesIO()
                        crop.save(buffer, format="JPEG", quality=80)
                        record["screenshot"] = base64.b64encode(buffer.getvalue()).decode()
                        temporary = staged.with_suffix(".tmp")
                        temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
                        temporary.replace(staged)
                        sent += flush(staged)
                    elif status in OTHER:
                        staged.with_suffix(".ignored").touch()
                if sent:
                    note(f"{phase} · {name} 列表回传已确认 {sent} 件 · {latest}")
                if phase == "历史" and latest <= ceiling:
                    previous_cursor = checkpoint.get("older")
                    # Keep the boundary day inclusive, including any items that still need a screenshot.
                    reached = max((key[0] for key in gaps),default=latest)
                    if previous_cursor is None or reached.isoformat() < previous_cursor:
                        checkpoint["older"] = reached.isoformat()
                        write_checkpoint(state_file,state)
                if ended:
                    if gaps:
                        raise RuntimeError(f"已到列表底部，仍有 {len(gaps)} 件未核实")
                    break
                adb("shell", "input", "swipe", frame.width//2, int(frame.height*.79),
                    frame.width//2, int(frame.height*.51), 550)
                time.sleep(.6)
                view = screen()
            else:
                raise RuntimeError("达到分页上限，尚未核实日期边界")
            if phase == "新增":
                checkpoint["daily"] = day.isoformat()
                checkpoint.setdefault("older",newest_floor.isoformat())
            else:
                checkpoint["complete"] = True
            write_checkpoint(state_file,state)
            note(phase + " · " + name + " 已扫完当前可见范围")
            return True
        except InterruptedError:
            raise
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
            note(f"{phase} · {name} 待续采 {error}")
            return False

    streams, limited = [], []
    for category, brands in BRANDS.items():
        # Prefer the category feed so results are not limited to the known brand list.
        try:
            view = search("",category)
        except (RuntimeError,OSError,ValueError) as error:
            limited.append(category)
            note(f"{category} · 全部品牌入口未核实，改用逐品牌采集 · {error}")
            streams.extend((category,brand) for brand in brands)
        else:
            streams.append((category,""))
            scan(category,"","新增",view)
    for category,brand in streams:
        if brand:
            scan(category,brand,"新增")
    for category,brand in streams:
        scan(category,brand,"历史")
    for staged in directory.glob("*.json"):
        flush(staged)
    covered = sum(bool(state.get(category+":"+brand,{}).get("complete")) for category,brand in streams)
    pending = len(list(directory.glob("*.json")))
    daily = sum(state.get(category+":"+brand,{}).get("daily")==day.isoformat() for category,brand in streams)
    scope = " · 全品牌入口待核实：" + "、".join(limited) if limited else ""
    note(f"新增检查 {daily}/{len(streams)}，历史扫完 {covered}/{len(streams)}，待回传 {pending} 件{scope}")
    return daily == covered == len(streams) and pending == 0


