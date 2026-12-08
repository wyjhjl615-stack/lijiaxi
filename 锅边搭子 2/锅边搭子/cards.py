"""检索「做菜卡」中的中文 Markdown 和纯文本，返回可以核对的原文。"""

import math
import os
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

import card_vectors


CARDS_DIR = Path(__file__).resolve().parent / "做菜卡"
_SAVED_MARKER = re.compile(r"<!-- 锅边搭子个人做菜卡 ([0-9a-f]{64}) -->")
_PERSONAL_QUERY = re.compile(
    r"(?:(?:上次|上回|之前|以前|刚才|刚刚)?(?:我自己|我)?(?:保存|存下|存|收藏)(?:起来|下来|过|好|了)?的"
    r"|(?:上次|上回)(?:做过的|那(?:个|张|道|份|盘|碗))|我的收藏)"
)
COMMON_TERMS = {
    "什么", "什么时候", "么时", "时候", "什么时", "么时候", "怎么", "怎么办", "怎么做",
    "该怎", "该怎么", "么办", "怎样", "如何", "已经", "刚才", "现在", "需要", "不要",
    "应该", "一下", "有点", "可以", "不能", "能不能", "要不", "这个", "那个", "会不",
    "会不会", "以后", "然后", "一点", "一点点", "不想", "一个", "个什", "这样", "是不是",
    "做什", "能做", "我有", "家里", "手边", "先做", "好吃", "做菜", "家常", "做法",
    "只有", "一口", "口锅", "一口锅", "今天", "用锅", "怎么炒", "做点", "道菜",
}

# 保留“不”“没”等词。比如“没有番茄”和“番茄太多”会指向不同的卡。
SYNONYMS = (
    (r"西红柿|蕃茄", "番茄"),
    (r"马铃薯|洋芋", "土豆"),
    (r"圆葱头|圆葱", "洋葱"),
    (r"上海青|小油菜|小白菜", "青菜"),
    (r"甜椒|柿子椒|菜椒", "青椒"),
    (r"鸡胸肉|鸡腿肉|鸡胸脯", "鸡肉"),
    (r"黏锅|沾锅|粘底|黏底", "粘锅"),
    (r"泌水|水汪汪|出汤|汤太多|汤很多|水太多|水很多|好多水|水有点多", "出水"),
    (r"结团|成坨|结坨|一坨", "结块"),
    (r"只一口锅|只有一个锅|一只锅|一个锅", "一口锅"),
    (r"用光了|没有了|用完了", "没有"),
)


def _normalize(text):
    text = unicodedata.normalize("NFKC", text).lower()
    for pattern, replacement in SYNONYMS:
        text = re.sub(pattern, replacement, text)
    return text


def is_personal_recipe_query(text):
    return bool(_PERSONAL_QUERY.search(text))


def requested_recipe(text):
    """仅提取明确点菜的问法；选菜、补救及资料库限定的问题仍走普通检索。"""
    text = re.sub(r"\s+", "", text).strip("。！？!? ")
    if is_personal_recipe_query(text) or re.search(r"库里|卡库|卡片|做菜卡|根据.{0,5}菜谱|按.{0,5}菜谱|或者|还是做", text):
        return ""
    text = re.sub(r"^(?:请问[，,]?|请|麻烦你|我想知道|我想学一下|可以教我一下|换道菜[，,])", "", text)
    # 口味、器具等补充仍通过完整的聊天原话发送给模型，不把它们拼进菜名。
    text = re.split(r"[，,。；;？?]", text, maxsplit=1)[0]
    match = re.fullmatch(
        r"(.+?)(?:怎么做|咋做|怎样做|如何做|的(?:家常)?做法)(?:好吃)?[呀啊呢吗]?"
        r"|(?:教我(?:怎么)?做|我想(?:学做|做)|怎么做|如何做|怎样做|你会做)(.+?)[吗呢呀吧]?", text)
    if not match:
        return ""
    dish = next(part for part in match.groups() if part).strip("《》「」“”")
    if (not re.fullmatch(r"[\w·-]{2,28}", dish) or
            re.search(r"什么|哪些|这个|那个|这道|那道|食材|手头|手上|家里|剩下|已经|"
                      r"如果|卡片|菜谱|库里|按.+|我有|我想|不想|没有|只有|和.+能|可以|过敏", dish)):
        return ""
    return dish


def _dish_key(name):
    return _normalize(name).replace("炒鸡蛋", "炒蛋").removeprefix("家常")


def _terms(text):
    result = set()
    for part in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", text):
        if part.isascii():
            result.add(part)
        else:
            for length in (2, 3):
                result.update(part[i:i + length] for i in range(len(part) - length + 1))
    return result - COMMON_TERMS


def _excerpts(text):
    start = 0
    while start < len(text):
        stop = min(start + 450, len(text))
        if stop < len(text):
            split = max(text.rfind(mark, start + 220, stop) for mark in ("\n", "。", "！", "？"))
            if split != -1:
                stop = split + 1
        excerpt = text[start:stop].strip()
        if excerpt:
            yield excerpt
        start = stop


def _read_card(path):
    text = path.read_text(encoding="utf-8-sig").strip()
    title = path.stem
    line, _, rest = text.partition("\n")
    if line.startswith("# "):
        title = line[2:].strip() or title
        text = rest.lstrip()
    aliases = []
    ingredients = []
    save_id = ""
    while text:
        line, _, rest = text.partition("\n")
        marker = _SAVED_MARKER.fullmatch(line)
        if marker:
            save_id = marker[1]
            text = rest.lstrip()
            break
        metadata = re.fullmatch(r"(检索词|主料)\s*[:：](.*)", line)
        if not metadata:
            break
        values = aliases if metadata[1] == "检索词" else ingredients
        values.extend(_normalize(s.strip()) for s in re.split(r"[、，,|]", metadata[2]) if s.strip())
        text = rest.lstrip()
    return title, aliases, set(ingredients), text, save_id


def _card_files(directory):
    if directory is None:
        folder = CARDS_DIR
    else:
        if not str(directory).strip():
            raise ValueError("请填入做菜卡文件夹的路径。")
        try:
            folder = Path(directory).expanduser()
        except (TypeError, RuntimeError) as error:
            raise ValueError("无法识别这个做菜卡路径。请填入文件夹的完整路径。") from error
    try:
        files = sorted(path for path in folder.iterdir()
                       if path.suffix.lower() in {".md", ".txt"} and not path.name.startswith(".")
                       and not path.is_symlink() and path.is_file())
    except (FileNotFoundError, NotADirectoryError):
        raise ValueError("找不到这个文件夹，请检查路径，选择存放做菜卡的目录。") from None
    except OSError:
        raise ValueError("无法读取这个做菜卡文件夹，请检查访问权限。") from None
    for path in files:
        try:
            title, aliases, ingredients, body, save_id = _read_card(path)
        except (OSError, UnicodeError):
            continue
        if body and "\x00" not in body:
            yield path, title, aliases, ingredients, body, save_id


def _valid_title(text):
    if not isinstance(text, str):
        return False
    text = unicodedata.normalize("NFKC", text)
    return bool(text.strip() and len(text.encode("utf-8")) <= 190 and not text.strip().startswith(".")
                and not re.search(r'[/\\:*?"<>|]', text)
                and not any(unicodedata.category(char).startswith("C") or char in "\u2028\u2029" for char in text))


def save_recipe_card(directory, title, body, save_id, *, original_title="") -> Path:
    """把一次明确提交原子保存到所选目录。同一次提交可重试，已有文件始终保留。"""
    if not _valid_title(title):
        raise ValueError("请输入单行菜名，最多 190 个 UTF-8 字节，不含路径或特殊文件名字符。")
    if not isinstance(body, str) or not body.strip() or len(body) > 12000:
        raise ValueError("请填写做法正文，最多 12000 字。")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", body):
        raise ValueError("做法里含有无法保存的控制字符，请重新输入。")
    if not isinstance(save_id, str) or not save_id.strip() or len(save_id) > 200:
        raise ValueError("找不到这条食谱的保存标识，请重新打开保存表单。")
    if not directory or not str(directory).strip():
        raise ValueError("请先选择做菜卡文件夹。")
    folder = Path(directory).expanduser().resolve()
    if not folder.is_dir():
        raise ValueError("当前做菜卡文件夹不存在，请重新选择。")
    title = title.strip()
    body = body.replace("\r\n", "\n").replace("\r", "\n").strip()
    identity = sha256(save_id.encode("utf-8")).hexdigest()
    # 原菜名只作为单行检索词，不用作文件名；改名后仍能按原来的叫法找到。
    alias = " ".join(original_title.split())[:160] if isinstance(original_title, str) else ""
    metadata = f"检索词：{alias}\n" if alias and alias != title else ""
    content = f"# {title}\n{metadata}<!-- 锅边搭子个人做菜卡 {identity} -->\n\n{body}\n"

    # Mac 上给目录上锁，无需在用户文件夹留锁文件；不同浏览器窗口也不会重复保存。
    import fcntl
    directory_fd = os.open(folder, os.O_RDONLY)
    temporary = None
    try:
        fcntl.flock(directory_fd, fcntl.LOCK_EX)
        for path, _, _, _, _, existing_id in _card_files(folder):
            if existing_id == identity:
                if path.read_text(encoding="utf-8") == content:
                    return path
                raise ValueError(f"这条回复已经保存为「{path.name}」。可打开已有文件继续修改。")
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, prefix=".做菜卡-", delete=False) as draft:
            temporary = Path(draft.name)
            draft.write(content)
            draft.flush()
            os.fsync(draft.fileno())
        version = 1
        while True:
            suffix = "" if version == 1 else "（我的做法）" if version == 2 else f"（我的做法 {version - 1}）"
            target = folder / f"{title}{suffix}.md"
            try:
                os.link(temporary, target)
                return target
            except FileExistsError:
                version += 1
    finally:
        os.close(directory_fd)
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def inspect_card_folder(directory=None) -> int:
    """返回该目录顶层有效 UTF-8 卡片数，供界面切换资料库前核对。"""
    count = sum(1 for _ in _card_files(directory))
    if not count:
        raise ValueError("这个文件夹里还没有可用的做菜卡。请放入有正文的 UTF-8 .md 或 .txt 文件。")
    return count


def _asking_for_menu(query):
    query = re.sub(r"[\s，,。！？!?、]", "", query)
    if re.search(r"(?:菜谱|食谱|做菜卡|卡片|资料)(?:库|文件夹|目录)(?:里[面头]?|中|内)?都?(?:有什么|有啥|有哪些|收录了哪些)|"
                 r"(?:做菜卡|菜谱|食谱|菜单|卡片|菜品)(?:清单|列表|总览)|(?:列出|浏览)(?:当前|所有|全部)?(?:菜名|菜谱|菜单|做菜卡)", query):
        return True
    # 完整匹配以区分“你能做什么菜”和“豆腐能做什么菜”，后者仍按食材查。
    return bool(re.fullmatch(
        r"(?:请问|请|我想知道|那|你|您|都|还|一般|平时|现在|今天|给我|帮我|能|会|可以|擅长)*"
        r"(?:做|教我做|推荐|有)(?:些什么|点什么|点啥|些|点|几个|几道|一些|几种|什么|啥|哪些)(?:好吃的|不同的|拿手的)?"
        r"(?:家常菜|菜品|菜|吃的|菜谱|食谱)?(?:呢|呀|吗|吧)?", query))


@dataclass
class Passage:
    source: str
    title: str
    excerpt: str
    aliases: list
    ingredients: set
    body: str
    saved_by_user: bool

    def for_embedding(self):
        # 问题可能只描述困境。保留标题和做法原文，让模型同时读到场景和处理办法。
        return f"{self.title[:80]}\n{self.excerpt}\n{'、'.join(sorted(self.ingredients))} {'、'.join(self.aliases)}".strip()


def _library(directory):
    rows = [Passage(path.name, title, excerpt, aliases, ingredients, body, bool(save_id))
            for path, title, aliases, ingredients, body, save_id in _card_files(directory)
            for excerpt in _excerpts(body)]
    folder = Path(directory).expanduser() if directory is not None else CARDS_DIR
    path = card_vectors.index_path(folder, CARDS_DIR)
    sources = [row.source for row in rows]
    texts = [row.for_embedding() for row in rows]
    return rows, path, sources, texts


def card_index_status(directory=None):
    rows, path, sources, texts = _library(directory)
    signature = card_vectors.fingerprint(sources, texts)
    ready = bool(rows) and card_vectors.read_index(path, signature, len(rows)) is not None
    return len(set(sources)), len(rows), ready


def build_card_index(directory=None):
    rows, path, sources, texts = _library(directory)
    if not rows:
        raise ValueError("这个文件夹里还没有可用的做菜卡。请放入有正文的 UTF-8 .md 或 .txt 文件。")
    card_vectors.indexed_vectors(path, sources, texts, rebuild=True)
    return len(set(sources)), len(rows)


def _keyword_matches(rows, query):
    compact = re.sub(r"\s+", "", query)
    keywords = _terms(query)
    frequency = Counter()
    features = []
    complete = set()
    for row in rows:
        heading = _normalize(row.title)
        tags = _terms(heading) | _terms(" ".join(row.aliases)) | row.ingredients
        present = sum(food in compact and not re.search(r"(?:没有|没买|缺少|不吃|缺|没)" + re.escape(food), compact)
                      for food in row.ingredients)
        if present >= 2 and present == len(row.ingredients):
            complete.add(row.source)
        exact = max((len(term) for term in [heading, *row.aliases] if term and term in compact
                     and (len(term) >= 2 or term == compact)), default=0)
        words = _terms(_normalize(row.excerpt)) | tags
        frequency.update(words)
        features.append((tags, words, exact, present))

    scores = []
    for tags, words, exact, present in features:
        matched = keywords & words
        value = 0
        if exact or len(matched) >= 2 or matched & tags:
            value = sum(math.log1p(len(rows) / frequency[word]) * (2.2 if word in tags else 1)
                        for word in matched)
            value += 5 * min(exact, 12) + (18 * present if present >= 2 else 0)
        scores.append(value)
    picking_dinner = re.search(r"能做|可以做|做什么|做啥|推荐|做哪|能炒|能煮|能烧|食材搭配", query)
    ingredient_pair = re.fullmatch(r"[\u3400-\u9fff]{1,4}(?:和|与|配|、)[\u3400-\u9fff]{1,4}", compact)
    return scores, complete if picking_dinner or ingredient_pair else set()


def search_cards(query: str, directory=None) -> list[dict]:
    """按本地 BGE 余弦相似度与食材、菜名命中排序。每张卡取一段原文。"""
    if not isinstance(query, str) or not query.strip():
        return []
    query = query.strip()[:1800]
    personal = is_personal_recipe_query(query)
    if personal:
        query = _PERSONAL_QUERY.sub("", query).strip(" ，。！？!?")
    normalized = _normalize(query)
    if _asking_for_menu(normalized) or (personal and re.fullmatch(r"(?:有(?:什么|哪些)|都有啥|有哪些)?(?:做菜卡|菜谱|菜|卡片)?(?:有哪些|有什么|列表)?", normalized)):
        titles = [title for _, title, _, _, _, save_id in _card_files(directory) if not personal or save_id]
        if not titles:
            return []
        shown = titles[:30]
        scope = "这个文件夹中你保存的做菜卡" if personal else "这个文件夹"
        return [{"title": "当前做菜卡目录",
                 "text": f"{scope}共 {len(titles)} 张卡。以下是其中 {len(shown)} 张的标题：\n"
                         + "\n".join(f"· {title[:48]}" for title in shown)}]
    # 换菜时优先检索本次想做的菜，避免把明确放弃的菜名当作强匹配。
    clauses = re.split(r"[，,。；;！!？?]+", query)
    if any(re.search(r"想[吃做]|改做|换成|换做", clause) for clause in clauses):
        wanted = [clause for clause in clauses if clause.strip() and not
                  re.match(r"^\s*(?:别|不想|不要)(?:再)?[炒煮烧蒸做]", clause)]
        if wanted:
            query = "，".join(wanted)
            normalized = _normalize(query)
    rows, path, sources, texts = _library(directory)
    if not rows or (personal and not any(row.saved_by_user for row in rows)):
        return []
    vectors = card_vectors.indexed_vectors(path, sources, texts)
    cosines = vectors @ card_vectors.query_vector(query)
    lexical, allowed = _keyword_matches(rows, normalized)
    if personal:
        # 自写卡未必填写“主料”，完整食材约束只适用于一般选菜。
        allowed = set()
    dish = requested_recipe(query)
    if dish:
        key = _dish_key(dish)
        matches = [row for row in rows if any(_dish_key(name) == key for name in
                   (row.title, Path(row.source).stem, *row.aliases))]
        personal_matches = {row.source for row in matches if row.saved_by_user}
        original_names = {_dish_key(row.title) for row in matches if not row.saved_by_user}
        if original_names:
            # 例如原卡“蒸水蛋”有“鸡蛋羹”这个别名。原卡派生的个人版本也响应它。
            personal_matches.update(row.source for row in rows if row.saved_by_user and
                                    any(_dish_key(name) in original_names for name in (row.title, *row.aliases)))
        if personal and matches and not personal_matches:
            return []
        allowed = personal_matches or {row.source for row in matches}
        if not allowed and not personal:
            return []
        # “上次那个脆脆的水果炒蛋”可能只是一段描述；此时继续在收藏中按语义找。
        if not allowed:
            dish = ""
    # 当一张卡明显比其它卡更接近时，允许较低的语义分；相近的弱命中容易是噪声。
    best_by_card = {}
    for row, cosine in zip(rows, cosines):
        if personal and not row.saved_by_user:
            continue
        best_by_card[row.source] = max(float(cosine), best_by_card.get(row.source, -1.0))
    leaders = sorted(best_by_card.values(), reverse=True)[:2]
    semantic_floor = 0.46 if len(leaders) == 2 and leaders[0] - leaders[1] >= 0.06 else 0.48
    ranked = {}
    for row, cosine, keyword_score in zip(rows, cosines, lexical):
        if (personal and not row.saved_by_user) or (allowed and row.source not in allowed):
            continue
        similarity = float(cosine)
        # 在本地卡库的改写提问和无关问题上校准；低相关时允许返回空结果。
        if not dish and similarity < semantic_floor and (keyword_score < 5 or similarity < 0.32):
            continue
        # 关键词的加分有上限，换种说法也能靠语义进入候选。
        score = similarity + 0.11 * (1 - math.exp(-keyword_score / 30))
        if row.source not in ranked or score > ranked[row.source][0]:
            ranked[row.source] = (score, similarity, row)
    ordered = sorted(ranked.values(), key=lambda item: item[0], reverse=True)
    results = []
    for score, similarity, row in ordered[:3]:
        if score < ordered[0][0] - 0.075:
            break
        hit = {"title": row.title, "text": row.excerpt, "similarity": similarity}
        if row.saved_by_user:
            hit["saved_by_user"] = True
        if dish or row.saved_by_user:
            hit["recipe_body"] = row.body[:12000]
        results.append(hit)
    return results
