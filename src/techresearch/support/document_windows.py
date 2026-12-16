"""Bind explicit declarations and table rows to the delivered, verified document text."""

import re

from .passages import passage_span

_HEADING = re.compile(
    r"(?:^|\n\n)(?P<term>[a-zA-Z][a-zA-Z0-9_.-]{1,62}\s*(?:[:¶#]|\(\))"
    r"|--[a-zA-Z][a-zA-Z0-9_-]{1,62}(?:=\s*[a-zA-Z][a-zA-Z0-9_-]{0,40})?)\s*\Z"
)
_NEW = re.compile(r"^\s*(?:[-#>\x60$]|[^\n]{1,90}\s[¶#]|[\w.-]+\s*:)")
_TABLE = re.compile(r"(?m)^[^\n|]+\|[^\n]*\n[ |:-]*---[ |:-]*\n")
_TERM = re.compile(r"(?<![\w-])(?:--)?[a-zA-Z][a-zA-Z0-9_.-]*", re.ASCII)
_TYPED = re.compile(
    r"(?:^|\n\n)(?P<term>[a-zA-Z][a-zA-Z0-9_]{1,70}\s+\(\s*"
    r"(?:boolean|string|integer|real|enum|float)\s*\)\s*#)\s*\Z"
)


def _verified(entry, sent, n):
    if not entry or entry.get("kind") != "document" or not sent:
        return None
    c = entry["citation"]
    start, text = c.get("start"), c.get("quote")
    if (
        c.get("position_verified") is not True
        or not isinstance(text, str)
        or type(start) is not int
        or start < 0
        or start + len(text) != c.get("end")
        or not c.get("artifact_id")
        or not c.get("source_version_id")
        or not c.get("chunk_id")
    ):
        return None
    return passage_span(entry, sent, n, n, grouped=True)


def _quote(c, start, stop):
    return dict(start=c["start"] + start, end=c["start"] + stop, quote=c["quote"][start:stop])


def exception_clause(pair, entries, sent):
    """Use an explicit exception qualified by the immediately preceding default."""
    (key, n, statement), (other, m, _) = pair
    if key != other or m != n + 1:
        return None
    entry = entries.get(key)
    first, second = (_verified(entry, sent.get(key), i) for i in (n, m))
    if not first or not second:
        return None
    c = entry["citation"]
    heading, body = (c["quote"][slice(*p)] for p in (first, second))
    if not re.search(r"Default\s*:", heading, re.I) or not re.fullmatch(
        r"\s*This (?:value|setting|option) (?:is used|applies) (?:for|to) [\w -]+ "
        r"(?:that|which) (?:doesn['’]t|don't|do not|does not) have (?:a |an )?custom [\w -]+\.?\s*",
        " ".join(body.split()),
        re.I,
    ):
        return None
    if not re.search(r"(?:没有|不含|未设(?:置)?|无)(?:[使用设置了过]{0,3})?自定义", statement):
        return False
    if len(re.findall(r"\s¶", heading)) > 1 or re.search(r"也(?:适用|生效|受)|均|一律", statement):
        return False
    return [(key, _quote(c, *p)) for p in (first, second)]


def definition(pair, entries, sent, breaks, *, typed=False):
    """Only attach an orphan declaration to the very first definition of the next chunk."""
    (first, n, statement), (second, m, _) = pair
    if first == second or m != 1:
        return None
    a, b = entries.get(first), entries.get(second)
    lspan = _verified(a, sent.get(first), n)
    rspan = _verified(b, sent.get(second), m)
    if not lspan or not rspan:
        return None
    left, right = a["citation"], b["citation"]
    if (
        any(left.get(k) != right.get(k) for k in ("source_version_id", "artifact_id", "page"))
        or left["chunk_id"] == right["chunk_id"]
        or lspan[1] != len(left["quote"])
        or rspan[0] != 0
        or (left["source_version_id"], left["artifact_id"], left["end"], right["start"])
        not in breaks
    ):
        return None
    match = _HEADING.search(left["quote"][slice(*lspan)])
    if typed and not match:
        match = _TYPED.search(left["quote"][slice(*lspan)])
    if not match:
        return None
    term = match["term"]
    name = _TERM.match(term)[0]
    if name not in _TERM.findall(statement):
        return None
    raw = right["quote"][slice(*rspan)]
    body = raw.split("\n\n", 1)[0]
    if not body.strip() or _NEW.match(body) or len(body.strip()) < 4:
        return None
    if re.search(r"\b(?:usually|typically|often)\b", body, re.I) and not re.search(
        "通常|一般|常|往往|多用于", statement
    ):
        return None
    if (
        "=" in term
        and "=" in statement
        and re.sub(r"\s+", "", term) not in re.sub(r"\s+", "", statement)
    ):
        return None
    return [
        (first, _quote(left, lspan[0] + match.start("term"), lspan[0] + match.end("term"))),
        (second, _quote(right, 0, len(body))),
    ]


_FIELD = re.compile(
    r"^(?P<field>[a-z][a-z0-9_]+)\s+(?:bigint|integer|oid|text|numeric|double precision|"
    r"timestamp with time zone)\s+[A-Z][^\n]*$",
    re.M,
)


def field(item, entries, sent, brief, question):
    """Both stages must name the same field on the same delivered row."""
    key, number, claim = item
    entry = entries.get(key)
    if not (span := _verified(entry, sent.get(key), number)):
        return None
    citation = entry["citation"]
    terms = set(_TERM.findall(claim)) & set(_TERM.findall(question))
    rows = [m for m in _FIELD.finditer(citation["quote"]) if m["field"] in terms]
    if len(rows) != 1:
        return None
    row = rows[0]
    if not span[0] <= row.start() < row.end() <= span[1]:
        return None
    source = row[0]
    if re.search("手动|人工", claim) and not re.search(r"\bmanual(?:ly)?\b", source, re.I):
        return False
    if "自动" in claim and not re.search(r"\bauto\w*", source, re.I):
        return False
    if "Number of times" in source and re.search("时长|耗时|时间戳|单位.{0,3}秒", claim):
        return False
    if not isinstance(brief, dict) or not any(
        isinstance(line, str)
        and f"[{key}.{number}]" in line
        and row["field"] in _TERM.findall(line)
        for line in brief.get("facts", [])[:6]
    ):
        return None
    if len(source) > 600:
        return None
    return source, [(key, _quote(citation, row.start(), row.end()))]


def table_default(item, entries, sent):
    """Return a canonical check string and real witnesses, or False on a row conflict."""
    key, n, statement = item
    if "默认" not in statement:
        return None
    entry = entries.get(key)
    span = _verified(entry, sent.get(key), n)
    if not span:
        return None
    c = entry["citation"]
    source = c["quote"]
    table = _TABLE.search(source)
    if not table or table.end() > span[1]:
        return None
    columns = [field.strip().lower() for field in table[0].splitlines()[0].strip("|").split("|")]
    rows = []
    for match in re.finditer(r"[^\n]+", source[table.end() :]):
        line = match[0]
        cells = [x.strip() for x in line.strip("|").split("|")]
        if len(cells) != len(columns):
            break
        if cells[0] in _TERM.findall(statement):
            rows.append((cells, table.end() + match.start(), table.end() + match.end()))
    if not rows:
        return None
    if len(rows) != 1 or columns.count("default") != 1:
        return False
    cells, start, stop = rows[0]
    if not span[0] <= start < stop <= span[1] or stop - start > 600 or len(table[0]) > 600:
        return False
    value = cells[columns.index("default")]
    if not re.fullmatch(r"-?\d+(?:\.\d+)?", value):
        return None
    if re.findall(r"(?<![a-zA-Z_0-9])-?\d+(?:\.\d+)?", statement) != [value]:
        return False
    units = re.findall(r"\b(?:milliseconds?|seconds?|minutes?|hours?|days?)\b", cells[-1], re.I)
    unit = (
        " " + units[0]
        if len(units) == 1 and re.search(r"\d\s*(?:毫秒|秒|分钟|小时|天)", statement)
        else ""
    )
    check = f"{cells[0]} Default: {value}{unit}. {cells[-1]}"
    return check, [(key, _quote(c, *table.span())), (key, _quote(c, start, stop))]
