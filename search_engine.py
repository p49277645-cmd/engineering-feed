# -*- coding: utf-8 -*-
"""ENGFEED v3 — поисковый движок «ширина → глубина».
Зависимости: requests, beautifulsoup4 (html.parser, без lxml).
Использование в app.py:
    import search_engine as engine
    @app.route('/api/search')
    def api_search():
        return jsonify(engine.search(request.args.get('cat', ''),
                                     request.args.get('depth', 1),
                                     request.args.get('force') == '1'))
"""
import re
import time
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FTimeout
from datetime import datetime, date
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse, urljoin, urlunparse, quote, unquote, parse_qsl, urlencode
import xml.etree.ElementTree as ET

import requests
from bs4 import BeautifulSoup

# ----------------------------------------------------------------- настройки
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept-Language": "ru-RU,ru;q=0.9"}
TIMEOUT = 9          # c на запрос
WALL = 28            # c на весь запуск (с запасом до 30)
MAX_EXTRACT = 40     # извлечений за запуск
WORKERS = 7
TTL = 6 * 3600
DOMAIN_GAP = 1.0     # c между запросами к одному домену
WIKI_GAP = 0.35      # Википедия терпит чаще; иначе 40 статей не успеть за 30 c
MIN_SCORE = 40
LEVELS = {1: 20, 2: 15, 3: 10}   # сколько принимать на уровне
PARENTS = {2: 6, 3: 4}           # сколько родителей брать
GN_MAX_QUERIES, GN_MAX_CANDS = 4, 6

WHITELIST = """ru.wikipedia.org elementy.ru nplus1.ru mccme.ru kvantik.org trv-science.ru
olimpiada.ru scientificrussia.ru indicator.ru postnauka.ru cyberleninka.ru mathnet.ru
phys.msu.ru msu.ru spbu.ru habr.com metanit.com pythonru.com stepik.org cxem.net
easyelectronics.ru arduino.ru 3dtoday.ru radiokot.ru rosatom.ru strana-rosatom.ru
atomic-energy.ru roscosmos.ru nsu.ru mipt.ru mephi.ru bmstu.ru nstu.ru foxford.ru
interneturok.ru resh.edu.ru gramota.ru fipi.ru mathus.ru acmp.ru informatics.msk.ru
codeforces.com inp.nsk.su""".split()
WHITELIST.sort(key=len, reverse=True)   # phys.msu.ru раньше msu.ru
BLOCKED = ("vk.com", "ok.ru", "t.me", "youtube.com", "youtu.be", "facebook.com",
           "instagram.com", "twitter.com", "x.com", "telegram.org")
REP = {d: 10 for d in WHITELIST}
REP.update({"elementy.ru": 15, "mccme.ru": 15, "mathnet.ru": 15, "postnauka.ru": 14,
            "phys.msu.ru": 14, "nplus1.ru": 13, "trv-science.ru": 13, "indicator.ru": 13,
            "habr.com": 12, "cyberleninka.ru": 12, "rosatom.ru": 12, "roscosmos.ru": 12,
            "inp.nsk.su": 12, "ru.wikipedia.org": 12})

RSS_GENERAL = ["https://nplus1.ru/rss", "https://elementy.ru/rss",
               "https://trv-science.ru/feed/", "https://postnauka.ru/rss"]
HABR = "https://habr.com/ru/rss/hub/%s/all/"
GN_SITES = ["elementy.ru", "nplus1.ru", "trv-science.ru", "postnauka.ru", "indicator.ru",
            "scientificrussia.ru", "habr.com", "rosatom.ru", "roscosmos.ru", "3dtoday.ru"]

SCI = ["исследование", "эксперимент", "доказательство", "теорема", "гипотеза", "уравнение",
       "закономерность", "модель", "результаты", "метод", "вывод"]
MARK = re.compile(r"(?<!\w)(книга|скачать|pdf|epub|учебник|пособие|методичка|"
                  r"конспект лекций|read book|купить|цена|реклама)(?!\w)", re.I)
CAPTCHA = re.compile(r"captcha|капч[аи]|подтвердите,? что вы не робот|"
                     r"доступ (?:только )?для подписчиков|оформите подписку|"
                     r"enable javascript", re.I)
LETTER = re.compile(r"[^\W\d_]")
CYR = re.compile(r"[А-Яа-яЁё]")
FILL = re.compile(r"\b(объяснение|разбор)\b", re.I)
STOP = set("""и в во не что он на я с со как а то все она так его но да ты к у же вы за бы по
только ее мне было вот от меня еще нет о из ему теперь когда даже ну вдруг ли если уже или ни
быть был него до вас нибудь опять уж вам ведь там потом себя ничего ей может они тут где есть
надо ней для мы тебя их чем была сам чтоб без будто чего раз тоже себе под будет тогда кто этот
того потому этого какой совсем ним здесь этом один почти мой тем чтобы нее сейчас были куда зачем
всех никогда можно при наконец два об другой хоть после над больше тот через эти нас про всего
них какая много разве три эту моя впрочем хорошо свою этой перед иногда лучше чуть том нельзя
такой им более всегда конечно всю между это также которые который которая которое которых
является используется может быть такое""".split())
JUNK_H = {"содержание", "примечания", "ссылки", "литература", "см. также", "источники",
          "история", "галерея", "комментарии", "навигация", "внешние ссылки", "меню"}

# ----------------------------------------------------------------- категории
CATS = {}


def _c(cid, name, kw, q=None):
    CATS[cid] = {"name": name, "kw": kw,
                 "q": q or [" ".join(kw[:3]) + " объяснение", " ".join(kw[3:6]) + " разбор"]}


_c("phys9", "Физика 9 класс", ["механика", "кинематика", "динамика", "закон", "энергия", "импульс",
   "давление", "температура", "ток", "оптика"],
   ["физика механика законы сохранения объяснение", "физика термодинамика электричество оптика разбор"])
_c("olympphys", "Олимпиады физика", ["олимпиад", "задач", "механика", "колебан", "волн",
   "интерференц", "дифракц", "резонанс", "момент", "энерг"])
_c("prog", "Программирование Rust/Python", ["rust", "python", "алгоритм", "структур", "сортировк",
   "граф", "дерев", "рекурс", "памят", "код"])
_c("olympprog", "Олимпиады информатика", ["олимпиад", "алгоритм", "задач", "граф", "динамическ",
   "дерев", "сортировк", "поиск", "сложност"])
_c("qphys", "Квантовая физика", ["квант", "фотон", "запутан", "суперпозиц", "волнов", "шрёдингер",
   "туннел", "спин", "кубит", "измерен"])
_c("qmech", "Квантовая механика", ["квант", "гамильтон", "оператор", "волнов", "шрёдингер", "спин",
   "туннел", "осциллятор", "собствен"])
_c("nucphys", "Ядерная физика", ["ядр", "радиоактив", "распад", "нейтрон", "протон", "изотоп",
   "делен", "синтез", "цепн", "реактор"])
_c("nucenergy", "Ядерная энергетика", ["аэс", "реактор", "ввэр", "рбмк", "бн-800", "топлив",
   "безопасност", "энергетик", "росатом", "станц"])
_c("astro", "Астрономия", ["астроном", "планет", "звезд", "чёрн", "дыр", "галактик", "комет",
   "астероид", "экзопланет", "телескоп"])
_c("rosatom", "Росатом", ["росатом", "атомн", "ледокол", "реактор", "твэл", "станц", "проект",
   "энергетик", "топлив", "флот"])
_c("roscosmos", "Роскосмос", ["роскосмос", "ракет", "космодром", "спутник", "орбит", "станц", "пуск",
   "космонавт", "байконур", "восточн"])
_c("math9", "Математика 9 профиль", ["алгебр", "геометр", "уравнен", "теорем", "неравенств",
   "прогресс", "функци", "треугольн", "окружност", "тригонометр"])
_c("chem9", "Химия 9 базовая", ["хими", "кислот", "основан", "соль", "оксид", "реакц", "электролиз",
   "гидролиз", "равновес", "моль"])
_c("rusoge", "Русский ОГЭ", ["русск", "орфограф", "пунктуац", "синтакс", "морфолог", "причаст",
   "деепричаст", "предложен", "изложен", "огэ"])
_VUZ = ["университет", "наука", "исследован", "лаборатор", "кафедра"]
_c("mephi", "МИФИ", ["мифи"] + _VUZ + ["физика"],
   ["МИФИ научные исследования лаборатория", "МИФИ ядерная физика кафедра"])
_c("mipt", "МФТИ", ["мфти", "физтех"] + _VUZ + ["физика"],
   ["МФТИ научные исследования лаборатория", "МФТИ физтех кафедра физика"])
_c("msu", "МГУ", ["мгу"] + _VUZ + ["физика"],
   ["МГУ научные исследования лаборатория", "МГУ физический факультет кафедра"])
_c("nsu", "НГУ", ["нгу", "новосибирск"] + _VUZ + ["физика"],
   ["НГУ Новосибирск научные исследования", "НГУ физический факультет лаборатория"])
_c("nstu", "НГТУ", ["нгту", "новосибирск"] + _VUZ + ["инженер"],
   ["НГТУ Новосибирск научные исследования", "НГТУ НЭТИ инженерия кафедра"])
_c("bmstu", "МГТУ Баумана", ["бауман", "мгту"] + _VUZ + ["инженер"],
   ["МГТУ Баумана научные исследования", "МГТУ Бауманка инженерия кафедра"])
_c("electronics", "Электроника", ["электроник", "микроконтроллер", "arduino", "esp32", "stm32", "плат",
   "резистор", "транзистор", "усилител", "пайк"])
_c("print3d", "3D-печать инженерная", ["3d", "печать", "fdm", "филамент", "слайсер", "адгез",
   "усадк", "аддитивн", "прототип", "тополог"])

HABR_HUBS = {"prog": ["rust", "python", "algorithms"], "olympprog": ["algorithms"],
             "electronics": ["electronics"], "print3d": ["3d_printing"]}
for _k in ("phys9", "olympphys", "qphys", "qmech", "nucphys", "astro"):
    HABR_HUBS[_k] = ["physics"]

# ------------------------------------------------------------ состояние (RAM)
CACHE = {}                                  # (cat, depth) -> {ts, items, stats}
SEEN = defaultdict(dict)                    # cat -> {norm_url: depth}
BAD = set()                                 # постоянно отвергнутые norm_url
ACC = defaultdict(lambda: defaultdict(list))  # cat -> depth -> [meta]
USED = defaultdict(set)                     # cat -> url родителей, уже раскрытых
_RSS = {}                                   # feed -> (ts, items)
_locks, _locks_guard = {}, threading.Lock()
_last, _lk = {}, threading.Lock()


# ------------------------------------------------------------------- утилиты
def _host(u):
    return urlparse(u).netloc.lower().split(":")[0]


def dom(host):
    host = host.lower().split(":")[0]
    for d in WHITELIST:
        if host == d or host.endswith("." + d):
            return d
    return None


def blocked(host):
    host = host.lower().split(":")[0]
    return any(host == b or host.endswith("." + b) for b in BLOCKED)


def norm(url):
    u = urlparse(url.strip())
    h = u.netloc.lower()
    h = h[4:] if h.startswith("www.") else h
    h = h.replace("ru.m.wikipedia.org", "ru.wikipedia.org")
    q = [(k, v) for k, v in parse_qsl(u.query)
         if not k.startswith("utm_") and k not in ("yclid", "fbclid", "gclid", "from")]
    return urlunparse(("https", h, unquote(u.path).rstrip("/") or "/", "", urlencode(q), ""))


def wiki_url(title):
    return "https://ru.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="()_,'")


def wiki_title(url):
    p = urlparse(url).path
    return unquote(p[len("/wiki/"):]).replace("_", " ") if p.startswith("/wiki/") else None


def _wait(host, gap, deadline):
    with _lk:
        now = time.time()
        t = max(now, _last.get(host, 0.0) + gap)
        if t > deadline - 1:
            return False
        _last[host] = t
    if t > now:
        time.sleep(t - now)
    return True


def _pdate(s):
    try:
        return datetime.strptime(s.strip()[:10], "%Y-%m-%d").date()
    except Exception:
        try:
            return parsedate_to_datetime(s).date()
        except Exception:
            return None


class Ctx:
    def __init__(self):
        self.t0 = time.time()
        self.deadline = self.t0 + WALL
        self.rej = Counter()
        self.prov = Counter()
        self.lock = threading.Lock()
        self.cands = {}
        self.gn_q = 0
        self.gn_c = 0

    def left(self):
        return self.deadline - time.time()

    def get(self, url, **kw):
        host = _host(url)
        gap = WIKI_GAP if host.endswith("wikipedia.org") else DOMAIN_GAP
        if self.left() < 1.5 or not _wait(host, gap, self.deadline):
            return None
        try:
            return requests.get(url, headers=UA, timeout=min(TIMEOUT, max(2, self.left())), **kw)
        except requests.RequestException:
            return None


# ----------------------------------------------------------------- источники
def wiki_search(ctx, q, n=8):
    out = []
    r = ctx.get("https://ru.wikipedia.org/w/rest.php/v1/search/page", params={"q": q, "limit": n})
    try:
        for p in r.json().get("pages", []):
            out.append(p["title"])
    except Exception:
        pass
    if not out:
        r = ctx.get("https://ru.wikipedia.org/w/api.php", params={
            "action": "query", "list": "search", "srsearch": q, "srlimit": n,
            "srnamespace": 0, "format": "json"})
        try:
            out = [h["title"] for h in r.json()["query"]["search"]]
        except Exception:
            pass
    return out


def wiki_related(ctx, title):
    """Ссылки и категории статьи (MediaWiki API) -> (links, cats)."""
    r = ctx.get("https://ru.wikipedia.org/w/api.php", params={
        "action": "query", "prop": "links|categories", "titles": title, "pllimit": 200,
        "plnamespace": 0, "cllimit": 30, "clshow": "!hidden", "format": "json"})
    links, cats = [], []
    try:
        for p in r.json()["query"]["pages"].values():
            links += [x["title"] for x in p.get("links", [])]
            cats += [x["title"].split(":", 1)[-1] for x in p.get("categories", [])]
    except Exception:
        pass
    return links, cats


def parse_rss(content):
    out = []
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return out
    for it in root.iter("item"):
        t = (it.findtext("title") or "").strip()
        l = (it.findtext("link") or "").strip()
        d = BeautifulSoup(it.findtext("description") or "", "html.parser").get_text(" ")[:600]
        p = it.findtext("pubDate") or ""
        if t and l:
            out.append((t, l, d, p))
    return out


def rss_items(ctx, feed):
    c = _RSS.get(feed)
    if c and time.time() - c[0] < 1800:
        return c[1]
    r = ctx.get(feed)
    items = parse_rss(r.content) if r is not None and r.status_code == 200 else []
    if items:
        _RSS[feed] = (time.time(), items)
    return items


def gnews(ctx, q):
    with ctx.lock:
        if ctx.gn_q >= GN_MAX_QUERIES:
            return []
        ctx.gn_q += 1
    qq = q + " (" + " OR ".join("site:" + s for s in GN_SITES) + ")"
    r = ctx.get("https://news.google.com/rss/search",
                params={"q": qq, "hl": "ru", "gl": "RU", "ceid": "RU:ru"})
    if r is None or r.status_code != 200:
        return []
    return [(re.sub(r"\s+-\s+[^-]+$", "", t), l, p) for t, l, _d, p in parse_rss(r.content)[:3]]


# ----------------------------------------------------------------- извлечение
KILL = ["script", "style", "nav", "header", "footer", "aside", "form", "noscript", "svg", "iframe"]
JUNK_SEL = ".mw-editsection, sup.reference, .navbox, .reflist, .hatnote, .toc, #toc, " \
           ".mw-references-wrap, .noprint, .metadata"


def extract(soup, url):
    title = ""
    og = soup.find("meta", property="og:title")
    if og and og.get("content"):
        title = og["content"].strip()
    elif soup.title and soup.title.string:
        title = soup.title.string.strip()
    title = re.sub(r"\s*[—|\-–]\s*(Википедия|Wikipedia).*$", "", title)
    dt = None
    m = soup.find("meta", property="article:published_time")
    if m and m.get("content"):
        dt = _pdate(m["content"])
    if not dt:
        t = soup.find("time")
        if t and t.get("datetime"):
            dt = _pdate(t["datetime"])
    for t in soup(KILL):
        try:
            t.decompose()
        except Exception:
            pass
    for t in soup.select(JUNK_SEL):
        try:
            t.decompose()
        except Exception:
            pass
    node = soup.select_one("#mw-content-text") or soup.find("article") or soup.find("main")
    if node is None or len(node.get_text()) < 1500:
        cands = [x for x in soup.select("[class*=text],[class*=body],[class*=content],"
                                        "[class*=article],[class*=post]")
                 if x.name in ("div", "section")]
        node = max(cands, key=lambda x: len(x.get_text()), default=None) or soup.body or soup
    lines = [re.sub(r"\s+", " ", l).strip() for l in node.get_text("\n").split("\n")]
    paras = [l for l in lines if len(l) > 40]
    heads = []
    for h in node.find_all(["h2", "h3", "h4"]):
        tx = re.sub(r"\[.*?\]", "", h.get_text(" ")).strip()
        if tx:
            heads.append((int(h.name[1]), tx))
    links = []
    for a in node.find_all("a", href=True):
        h = a["href"]
        if h.startswith(("#", "mailto:", "javascript:")):
            continue
        links.append(urljoin(url, h).split("#")[0])
    return {"title": title, "text": "\n".join(paras), "paras": paras, "heads": heads,
            "links": links[:150], "date": dt}


def fetch(ctx, c):
    r = ctx.get(c["url"])
    if r is None or r.status_code != 200 or len(r.content) > 4_000_000:
        return None
    if "html" not in r.headers.get("content-type", "html").lower():
        return None
    fh = _host(r.url)
    if blocked(fh):
        return {"early": "blocked"}
    if not dom(fh):          # типичный исход для редиректов news.google.com
        return {"early": "domain"}
    d = extract(BeautifulSoup(r.content, "html.parser"), r.url)
    d["url"] = r.url.split("#")[0]
    return d


# ------------------------------------------------------------------- скоринг
def score(title, d, dm, depth, kws):
    text = d["text"]
    low = (title + " " + text).lower()
    nkw = sum(1 for k in kws if k in low)
    s = min(30, 5 * nkw)
    s += sum(5 for t in (2500, 6000, 12000, 25000) if len(text) >= t)
    s += min(20, 2 * sum(1 for w in SCI if w in low))
    s += min(15, REP.get(dm, 10))
    s += min(10, sum(1 for p in d["paras"] if len(p) > 100))
    if d["date"]:
        age = (date.today() - d["date"]).days
        s += 5 if age <= 30 else 3 if age <= 180 else 1 if age <= 365 else 0
    s += {1: 0, 2: 3, 3: 5}[depth]
    return min(100, s), nkw


def judge(c, d, depth, kws):
    """-> (item_meta | None, reason | None)"""
    if d is None:
        return None, "fetch"
    if "early" in d:
        return None, d["early"]
    dm = dom(_host(d["url"]))
    if not dm:
        return None, "domain"
    text = d["text"]
    letters = len(LETTER.findall(text))
    if letters == 0 or len(CYR.findall(text)) / letters < 0.80:
        return None, "lang"
    if CAPTCHA.search(text[:3000]) and len(text) < 6000:
        return None, "blocked"
    if len(text) < (2500 if depth == 1 else 3500):
        return None, "short"
    title = d["title"] if len(d["title"]) >= len(c["title"]) else c["title"]
    if MARK.search(title + " " + text[:2000]):
        return None, "blocked"
    sc, nkw = score(title, d, dm, depth, kws)
    if sc < MIN_SCORE or (depth >= 2 and nkw < 2):
        return None, "score"
    dt = d["date"] or c.get("date")
    first = next((p for p in d["paras"] if len(p) > 100), d["paras"][0] if d["paras"] else "")
    item = {"title": title[:200], "url": d["url"], "source": dm, "score": sc,
            "length": len(text), "minutes": max(1, round(len(text) / 1200)),
            "excerpt": first[:300], "date": dt.isoformat() if dt else "",
            "depth": depth, "parent": c.get("parent")}
    meta = {"item": item, "text": text[:20000], "heads": d["heads"], "links": d["links"],
            "wiki": wiki_title(d["url"]) if dm == "ru.wikipedia.org" else None}
    return meta, None


# -------------------------------------------------------------- планирование
def text_terms(meta, depth, kws):
    lv = (2, 3) if depth <= 2 else (3, 4)       # на уровень 3 берём h3/h4
    out = []
    for lvl, h in meta["heads"]:
        hl = h.lower()
        if lvl in lv and 4 <= len(hl) <= 60 and hl not in JUNK_H and h not in out:
            out.append(h)
    out = out[:3]
    words = re.findall(r"[а-яё]{6,}", meta["text"][:1500].lower())
    cnt = Counter(w for w in words if w not in STOP and not any(k in w for k in kws))
    out += [w for w, _ in cnt.most_common(2)]
    return out[:5]


def snow_links(meta, parent_url, seen):
    ph = _host(parent_url)
    out = []
    for l in meta["links"]:
        h = _host(l)
        p = urlparse(l).path.lower()
        if not dom(h) or blocked(h) or norm(l) == norm(parent_url) or len(p) < 4:
            continue
        if re.search(r"\.(pdf|jpg|jpeg|png|gif|zip|rar|mp3|mp4|docx?|xlsx?)$", p):
            continue
        if re.search(r"/(tag|tags|category|author|search|rss|feed|login|user)s?(/|$)", p):
            continue
        if h.endswith("wikipedia.org") and (":" in p or ph.endswith("wikipedia.org")):
            continue          # у Википедии погружение идёт через API, не через <a>
        n = norm(l)
        if n in seen or n in BAD or l in out:
            continue
        out.append(l)
        if len(out) >= 4:
            break
    return out


def level1_plan(cfg):
    qs = []
    for q in cfg["q"]:
        for v in (q, FILL.sub("", q)):
            v = " ".join(v.split())
            if v and v not in qs:
                qs.append(v)
    kws = cfg["kw"]
    for i in range(0, min(len(kws), 8) - 1, 2):
        qs.append(kws[i] + " " + kws[i + 1])
    gq = [" ".join(FILL.sub("", q).split()[:4]) for q in cfg["q"][:2]]
    return {"parent": None, "wq": qs[:8], "wn": 8, "gq": gq, "rss_terms": None,
            "direct": [], "rss_cap": 12}


def parent_plan(ctx, meta, cfg, depth, seen):
    kws = cfg["kw"]
    url = meta["item"]["url"]
    terms, direct = [], []
    if meta["wiki"]:
        links, cats = wiki_related(ctx, meta["wiki"])
        tl = meta["text"].lower()
        sc = sorted(((tl.count(t.lower()), t) for t in links
                     if 4 <= len(t) <= 50 and not re.search(r"\d{3,}", t)), reverse=True)
        terms = [t for n, t in sc if n >= 1][:4]
        direct = [wiki_url(t) for t in terms[:3]]
        terms += [c for c in cats if 4 <= len(c) <= 50 and not re.search(
            r"\d|Википеди|Статьи|Страницы|Шаблон|Незавершённ|Категория", c)][:2]
    if len(terms) < 3:
        terms += [t for t in text_terms(meta, depth, kws) if t not in terms]
    if not direct:
        direct = snow_links(meta, url, seen)
    return {"parent": url, "wq": terms[:3], "wn": 5, "gq": [t + " " + kws[0] for t in terms[:2]],
            "rss_terms": terms, "direct": direct, "rss_cap": 3}


def stems(terms):
    return [w[:6] for t in terms for w in re.findall(r"[а-яёa-z0-9]{5,}", t.lower())]


# ---------------------------------------------------------------- один запуск
def _interleave(lists):
    out, i = [], 0
    while any(i < len(l) for l in lists):
        out += [l[i] for l in lists if i < len(l)]
        i += 1
    return out


def _run(cat, depth, force):
    ctx = Ctx()
    cfg = CATS[cat]
    kws = cfg["kw"]
    note = None
    if depth > 1 and not ACC[cat].get(depth - 1):
        depth, note = 1, "no_parents: выполнен уровень 1"
    if force and depth == 1:
        for u in [u for u, d in SEEN[cat].items() if d == 1]:
            SEEN[cat].pop(u)
        ACC[cat][1] = []
        USED[cat].clear()
    seen = SEEN[cat]
    pool = ThreadPoolExecutor(6)

    def add(plan_i, url, title, prov, parent, dt="", gn=False):
        if not url.startswith("http"):
            return
        n = norm(url)
        with ctx.lock:
            if n in ctx.cands or n in seen or n in BAD:
                return
            if not gn:
                h = _host(url)
                if blocked(h):
                    ctx.rej["blocked"] += 1
                    return
                if not dom(h):
                    ctx.rej["domain"] += 1
                    return
            elif ctx.gn_c >= GN_MAX_CANDS:
                return
            else:
                ctx.gn_c += 1
            ctx.cands[n] = {"url": url, "title": title, "prov": prov, "parent": parent,
                            "date": _pdate(dt) if dt else None, "plan": plan_i}
            ctx.prov[prov] += 1

    try:
        # --- фаза A: ленты и планы (параллельно)
        feeds = RSS_GENERAL + [HABR % h for h in HABR_HUBS.get(cat, [])]
        f_rss = {pool.submit(rss_items, ctx, f): f for f in feeds}
        if depth == 1:
            plans = [level1_plan(cfg)]
        else:
            pool_all = [m for m in ACC[cat][depth - 1] if m["item"]["url"] not in USED[cat]]
            if not pool_all:
                USED[cat].clear()
                pool_all = ACC[cat][depth - 1]
            pool_all = sorted(pool_all, key=lambda m: -m["item"]["score"])[:PARENTS[depth]]
            f_pl = [pool.submit(parent_plan, ctx, m, cfg, depth, seen) for m in pool_all]
            plans = []
            for f in f_pl:
                try:
                    plans.append(f.result(timeout=max(1, ctx.left() - 8)))
                except Exception:
                    pass
        feed_items = []
        for f in f_rss:
            try:
                feed_items += f.result(timeout=max(1, ctx.left() - 8))
            except Exception:
                pass

        # --- фаза B: поиск кандидатов
        tasks = []
        for i, p in enumerate(plans):
            for q in p["wq"]:
                tasks.append(("wiki", i, q))
            for q in p["gq"]:
                tasks.append(("gnews", i, q))
        futs = {pool.submit(wiki_search if k == "wiki" else gnews, ctx, q,
                            *([plans[i]["wn"]] if k == "wiki" else [])): (k, i)
                for k, i, q in tasks}
        for i, p in enumerate(plans):               # RSS-фильтр и сноубол — без сети
            st = stems(p["rss_terms"]) if p["rss_terms"] else None
            cnt = 0
            for t, l, d, pub in feed_items:
                low = (t + " " + d).lower()
                hits = sum(1 for k in kws if k in low)
                ok = hits >= 1 if st is None else (any(s in low for s in st) and hits >= 1)
                if ok and cnt < p["rss_cap"]:
                    add(i, l, t, "rss", p["parent"], pub)
                    cnt += 1
            for l in p["direct"]:
                add(i, l, wiki_title(l) or "", "snowball", p["parent"])
        try:
            for f in as_completed(futs, timeout=max(1, ctx.left() - 10)):
                k, i = futs[f]
                try:
                    res = f.result()
                except Exception:
                    continue
                for r in res:
                    if k == "wiki":
                        add(i, wiki_url(r), r, "wiki", plans[i]["parent"])
                    else:
                        add(i, r[1], r[0], "gnews", plans[i]["parent"], r[2], gn=True)
        except FTimeout:
            pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    # --- порядок: по планам (родителям) по кругу, внутри — вики/rss/сноубол/gnews
    groups = defaultdict(lambda: defaultdict(list))
    for c in ctx.cands.values():
        groups[c["plan"]][c["prov"]].append(c)
    per_plan = [_interleave([g["wiki"], g["rss"], g["snowball"], g["gnews"]])
                for g in groups.values()]
    order = _interleave(per_plan)[:MAX_EXTRACT]

    # --- фаза C: извлечение и фильтры
    ex = ThreadPoolExecutor(WORKERS)
    futs = {ex.submit(fetch, ctx, c): c for c in order}
    accepted, got = [], set()
    try:
        for f in as_completed(futs, timeout=max(1, ctx.left())):
            got.add(f)
            c = futs[f]
            try:
                d = f.result()
            except Exception:
                d = None
            meta, why = judge(c, d, depth, kws)
            if why:
                ctx.rej[why] += 1
                if why in ("lang", "blocked", "domain"):
                    BAD.add(norm(c["url"]))
                continue
            n = norm(meta["item"]["url"])
            if n in seen or any(norm(a["item"]["url"]) == n for a in accepted):
                continue                                  # дубль после редиректа
            accepted.append(meta)
    except FTimeout:
        pass
    ex.shutdown(wait=False, cancel_futures=True)
    ctx.rej["fetch"] += sum(1 for f in futs if f not in got)

    accepted.sort(key=lambda m: -m["item"]["score"])
    accepted = accepted[:LEVELS[depth]]
    for m in accepted:
        seen[norm(m["item"]["url"])] = depth
        ACC[cat][depth].append(m)
    for p in (plans if depth > 1 else []):
        USED[cat].add(p["parent"])
    items = [m["item"] for m in accepted]
    rej = {k: ctx.rej.get(k, 0) for k in ("lang", "short", "domain", "blocked", "score", "fetch")}
    stats = {"found": len(ctx.cands), "accepted": len(items), "rejected": rej,
             "providers": {k: ctx.prov.get(k, 0) for k in ("wiki", "rss", "gnews", "snowball")},
             "depth": depth, "seconds": round(time.time() - ctx.t0, 1)}
    if note:
        stats["note"] = note
    CACHE[(cat, depth)] = {"ts": time.time(), "items": items, "stats": stats}
    return {"items": items, "cached": False, "stats": stats}


# ----------------------------------------------------------------- публичный API
def search(cat, depth=1, force=False):
    try:
        depth = max(1, min(3, int(depth)))
    except (TypeError, ValueError):
        depth = 1
    if cat not in CATS:
        return {"items": [], "cached": False, "stats": {
            "found": 0, "accepted": 0, "error": "unknown cat",
            "rejected": {k: 0 for k in ("lang", "short", "domain", "blocked", "score", "fetch")},
            "providers": {k: 0 for k in ("wiki", "rss", "gnews", "snowball")}}}

    def cached():
        c = CACHE.get((cat, depth))
        if c and not force and time.time() - c["ts"] < TTL:
            return {"items": c["items"], "cached": True, "stats": c["stats"]}

    r = cached()
    if r:
        return r
    with _locks_guard:
        lock = _locks.setdefault(cat, threading.Lock())
    with lock:
        return cached() or _run(cat, depth, force)
