"""자료 읽기: 기사 링크, 책·문서 파일, 붙여 넣은 글을 같은 모양으로 바꾼다. LLM을 부르지 않는다.

돌려주는 값: {"title", "url", "sections": [{"name", "text"}]}
"""
import io
import ipaddress
import json
import posixpath
import re
import socket
import zipfile
from urllib.parse import unquote, urljoin, urlsplit

import httpx
import trafilatura
from lxml import etree, html as lxml_html

MAX_PAGE = 3_000_000       # 기사 한 쪽의 바이트 수
MAX_UNZIPPED = 200_000_000 # 압축을 푼 책의 바이트 수
MIN_TEXT = 200             # 이보다 짧으면 본문을 찾지 못한 것으로 본다
PDF_PAGES = 10             # PDF는 이만큼씩 묶어 범위를 고르게 한다
FILE_TYPES = ["pdf", "epub", "docx", "txt", "md"]


class LoadError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 오류."""


def tidy(text: str) -> str:
    text = text.replace("\u00a0", " ").replace("\r\n", "\n").replace("\x00", "")
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", text)).strip()


def make(title: str, url: str, sections: list[tuple[str, str]]) -> dict:
    parts = [{"name": n or f"{i}번째 부분", "text": t} for i, (n, raw) in enumerate(sections, 1) if (t := tidy(raw))]
    if sum(len(p["text"]) for p in parts) < MIN_TEXT:
        raise LoadError("읽을 수 있는 글이 너무 짧습니다. 스캔한 PDF라면 글자를 읽을 수 없습니다. 본문을 복사해 '글 붙여넣기'에 넣어 주세요.")
    seen = {}
    for p in parts:                                   # 이름이 같은 장을 구분한다
        seen[p["name"]] = seen.get(p["name"], 0) + 1
        if seen[p["name"]] > 1:
            p["name"] += f" ({seen[p['name']]})"
    return {"title": tidy(title)[:200] or "제목 없음", "url": url, "sections": parts}


# ---------- 링크 ----------
def check_public(url: str) -> None:
    """서버 안쪽 주소를 읽게 하는 요청을 막는다."""
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise LoadError("http:// 또는 https://로 시작하는 주소를 넣어 주세요.")
    try:
        found = {i[4][0] for i in socket.getaddrinfo(p.hostname, p.port or 443, type=socket.SOCK_STREAM)}
    except (socket.gaierror, UnicodeError):
        raise LoadError("주소를 찾을 수 없습니다. 철자를 확인해 주세요.")
    if not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in found):
        raise LoadError("공개된 웹 주소만 읽을 수 있습니다.")


def fetch(url: str) -> tuple[str, bytes]:
    headers = {"User-Agent": "Mozilla/5.0 (compatible; threads-hitl-publisher)", "Accept-Language": "ko,en;q=0.8"}
    try:
        with httpx.Client(timeout=20, headers=headers) as client:
            for _ in range(5):                        # 옮겨 간 주소도 하나씩 확인하며 따라간다
                check_public(url)
                with client.stream("GET", url) as r:
                    if r.is_redirect:
                        url = urljoin(url, r.headers["location"])
                        continue
                    if r.status_code != 200:
                        raise LoadError(f"페이지를 열지 못했습니다(응답 {r.status_code}). 로그인이나 구독이 필요한 글이면 본문을 붙여 넣어 주세요.")
                    if "html" not in r.headers.get("content-type", ""):
                        raise LoadError("웹 페이지가 아닙니다. 파일이면 내려받아 '파일'에 올려 주세요.")
                    body = b""
                    for piece in r.iter_bytes():
                        body += piece
                        if len(body) > MAX_PAGE:
                            raise LoadError("페이지가 너무 큽니다. 본문을 붙여 넣어 주세요.")
                    return url, body
    except httpx.HTTPError:
        raise LoadError("페이지에 접속하지 못했습니다. 잠시 뒤 다시 하거나 본문을 붙여 넣어 주세요.")
    raise LoadError("주소가 계속 다른 곳으로 넘어갑니다.")


def parse_article(page: bytes, url: str) -> dict:
    raw = trafilatura.extract(page, url=url, output_format="json", with_metadata=True, include_comments=False)
    data = json.loads(raw) if raw else {}
    if len(data.get("text") or "") < MIN_TEXT:
        raise LoadError("이 페이지에서 본문을 찾지 못했습니다. 본문을 복사해 '글 붙여넣기'에 넣어 주세요.")
    return make(data.get("title") or urlsplit(url).hostname, url, [("본문", data["text"])])


def from_link(url: str) -> dict:
    url, page = fetch(url.strip())
    return parse_article(page, url)


# ---------- 파일 ----------
def read_pdf(data: bytes) -> tuple[str, list]:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise LoadError("암호가 걸린 PDF입니다. 암호를 풀고 올려 주세요.")
    # 줄 끝마다 들어간 줄바꿈을 이어 붙인다. 문장이 끝난 줄은 그대로 둔다
    pages = [re.sub(r"(?<![.?!”\"’:])\n(?=\S)", " ", p.extract_text() or "") for p in reader.pages]
    groups = [(f"{i + 1}~{min(i + PDF_PAGES, len(pages))}쪽", "\n".join(pages[i:i + PDF_PAGES])) for i in range(0, len(pages), PDF_PAGES)]
    return (reader.metadata.title if reader.metadata else "") or "", groups


def read_epub(data: bytes) -> tuple[str, list]:
    safe = etree.XMLParser(resolve_entities=False, no_network=True, recover=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
            raise LoadError("파일이 너무 큽니다.")
        opf = etree.fromstring(z.read("META-INF/container.xml"), safe).find(".//{*}rootfile").get("full-path")
        book = etree.fromstring(z.read(opf), safe)
        items = {i.get("id"): i for i in book.iterfind(".//{*}manifest/{*}item")}
        title, sections = book.findtext(".//{*}title") or "", []
        for ref in book.iterfind(".//{*}spine/{*}itemref"):
            item = items.get(ref.get("idref"))
            if item is None or "nav" in (item.get("properties") or ""):
                continue
            name = posixpath.normpath(posixpath.join(posixpath.dirname(opf), unquote(item.get("href"))))
            doc = lxml_html.fromstring(z.read(name), parser=lxml_html.HTMLParser(encoding="utf-8"))
            for junk in doc.xpath("//script|//style|//head"):
                junk.drop_tree()
            for block in doc.xpath("//p|//div|//h1|//h2|//h3|//li|//br|//blockquote"):
                block.tail = "\n" + (block.tail or "")
            head = doc.xpath("string((//h1|//h2|//h3)[1])").strip()
            text = doc.text_content()
            if len(text.strip()) >= 50:               # 표지나 빈 쪽은 뺀다
                sections.append((tidy(head).replace("\n", " ")[:60], text))
    return title, sections


def read_docx(data: bytes) -> tuple[str, list]:
    import docx
    d = docx.Document(io.BytesIO(data))
    sections = [["앞부분", []]]
    for p in d.paragraphs:
        if p.style and p.style.name in ("Heading 1", "Title") and p.text.strip():
            sections.append([p.text.strip()[:60], []])
        sections[-1][1].append(p.text)
    return d.core_properties.title or "", [(n, "\n".join(t)) for n, t in sections]


def read_text(data: bytes) -> tuple[str, list]:
    for encoding in ("utf-8-sig", "cp949"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise LoadError("글자 형식을 알 수 없습니다. UTF-8로 저장해 다시 올려 주세요.")
    return "", split_headings(text)


def split_headings(text: str) -> list[tuple[str, str]]:
    """마크다운 제목(# )이 있으면 장으로 나눈다."""
    parts = re.split(r"(?m)^#{1,2}\s+(.+)$", text)
    return [("앞부분", parts[0]), *zip((h.strip()[:60] for h in parts[1::2]), parts[2::2])] if len(parts) > 1 else [("본문", text)]


READERS = {"pdf": read_pdf, "epub": read_epub, "docx": read_docx, "txt": read_text, "md": read_text}


def from_file(name: str, data: bytes) -> dict:
    stem, _, kind = name.rpartition(".")
    if kind.lower() not in READERS:
        raise LoadError(f"읽을 수 있는 파일은 {', '.join(FILE_TYPES)}입니다. 한글(hwp) 파일은 PDF나 Word로 저장해 올려 주세요.")
    try:
        title, sections = READERS[kind.lower()](data)
    except LoadError:
        raise
    except Exception as e:                            # 깨진 파일은 라이브러리마다 다른 오류를 낸다
        print(f"{type(e).__name__}: {e}")
        raise LoadError("파일을 읽지 못했습니다. 파일이 깨지지 않았는지 확인해 주세요.")
    return make(title or stem, "", sections)


def from_text(text: str, title: str = "") -> dict:
    return make(title or "붙여 넣은 글", "", split_headings(text))
