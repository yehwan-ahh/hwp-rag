//! 글자 정규화, 보존율, 마크다운 표 줄 다루기. 파이썬 쪽 같은 이름의 함수와 결과가 같아야 한다.
use memchr::memmem;
use regex::Regex;
use std::collections::HashMap;
use std::sync::LazyLock;
use unicode_general_category::{get_general_category, GeneralCategory as G};

pub const MERGED: char = '\u{2060}'; // 병합으로 채워진 칸
pub const AUTO: char = '\u{2063}'; // 자동 번호

/// 파이썬 `re`의 `\s`, `str.isspace()`
pub fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

pub fn strip(s: &str) -> &str {
    s.trim_matches(is_space)
}

/// 파이썬 `str.isalnum()`: 문자와 숫자(①, ½ 포함)
pub fn is_word(c: char) -> bool {
    if c.is_ascii() {
        return c.is_ascii_alphanumeric();
    }
    if ('가'..='힣').contains(&c) {
        return true;
    }
    matches!(
        get_general_category(c),
        G::UppercaseLetter | G::LowercaseLetter | G::TitlecaseLetter | G::ModifierLetter | G::OtherLetter
            | G::DecimalNumber | G::LetterNumber | G::OtherNumber
    )
}

pub fn is_digit(c: char) -> bool {
    if c.is_ascii() { c.is_ascii_digit() } else { get_general_category(c) == G::DecimalNumber }
}

/// 기호와 공백을 뺀 글자
pub fn norm(s: &str) -> String {
    s.chars().filter(|&c| is_word(c)).collect()
}

/// 자동 번호를 뺀 뒤 정규화. 두 글자보다 짧으면 뺀다.
pub fn reference(parts: &[String]) -> Vec<String> {
    parts.iter().map(|p| norm(&without_auto(p))).filter(|p| p.chars().nth(1).is_some()).collect()
}

/// AUTO 두 개 사이를 지운다. 줄을 넘어가는 짝은 그대로 둔다.
fn without_auto(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut rest = s;
    while let Some(a) = rest.find(AUTO) {
        let after = &rest[a + AUTO.len_utf8()..];
        match after.find(AUTO) {
            Some(b) if !after[..b].contains('\n') => {
                out.push_str(&rest[..a]);
                rest = &after[b + AUTO.len_utf8()..];
            }
            _ => {
                out.push_str(&rest[..a + AUTO.len_utf8()]);
                rest = after;
            }
        }
    }
    out.push_str(rest);
    out
}

static IMAGE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"!\[[^\]\n]*\]\([^)\n]*\)").unwrap());
static TAG: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"</?[A-Za-z][^<>]*>").unwrap());

/// 원본 문단 중 결과에 그대로 들어 있는 비율 (글자 수로 가중)
pub fn coverage(reference: &[String], markdown: &str) -> Option<f64> {
    if reference.is_empty() {
        return None;
    }
    let output = norm(&TAG.replace_all(&IMAGE.replace_all(markdown, ""), ""));
    let (mut kept, mut total) = (0usize, 0usize);
    // 문단은 대개 순서대로 나오므로 바로 앞에서 찾은 곳부터 본다
    let mut from = 0;
    for part in reference {
        let size = part.chars().count();
        total += size;
        let near = (from + part.len() + 4096).min(output.len());
        let finder = memmem::Finder::new(part.as_bytes());
        let bytes = output.as_bytes();
        let found = finder.find(&bytes[from..near]).map(|i| i + from).or_else(|| finder.find(bytes));
        if let Some(i) = found {
            kept += size;
            from = i;
        }
    }
    Some(kept as f64 / total as f64)
}

/// 파이썬 `str.splitlines()`
pub fn lines(s: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let (mut start, mut chars) = (0, s.char_indices().peekable());
    while let Some((i, c)) = chars.next() {
        if matches!(c, '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}') {
            out.push(&s[start..i]);
            start = i + c.len_utf8();
            if c == '\r' && chars.peek().is_some_and(|&(_, n)| n == '\n') {
                chars.next();
                start += 1;
            }
        }
    }
    if start < s.len() {
        out.push(&s[start..]);
    }
    out
}

pub fn split_row(line: &str) -> Vec<&str> {
    let mut line = strip(line);
    line = line.strip_prefix('|').unwrap_or(line);
    if line.ends_with('|') && !line.ends_with("\\|") {
        line = &line[..line.len() - 1];
    }
    let (mut out, mut start, bytes) = (Vec::new(), 0, line.as_bytes());
    for i in memchr::memchr_iter(b'|', bytes) {
        if i == 0 || bytes[i - 1] != b'\\' {
            out.push(strip(&line[start..i]));
            start = i + 1;
        }
    }
    out.push(strip(&line[start..]));
    out
}

pub fn markdown_row<S: AsRef<str>>(cells: &[S]) -> String {
    let mut out = String::from("| ");
    for (i, c) in cells.iter().enumerate() {
        if i > 0 {
            out.push_str(" | ");
        }
        out.push_str(&c.as_ref().replace('\n', "<br>"));
    }
    out + " |"
}

/// `|---|:-:|` 같은 구분 줄인지
pub fn is_separator(line: &str) -> bool {
    let line = strip(line);
    let Some(inner) = line.strip_prefix('|').and_then(|x| x.strip_suffix('|')) else { return false };
    inner.split('|').all(|c| {
        let c = strip(c);
        let c = c.strip_prefix(':').unwrap_or(c);
        let c = c.strip_suffix(':').unwrap_or(c);
        !c.is_empty() && c.bytes().all(|b| b == b'-')
    })
}

/// 표시용 태그, 병합 표시, 줄바꿈을 정리한 칸 글자
pub fn cell_text(cell: &str) -> String {
    static INLINE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"</?(?:sup|sub|u|b|i|em|strong)>").unwrap());
    let mut text = if cell.contains('<') { INLINE.replace_all(cell, "").into_owned() } else { cell.to_owned() };
    if text.contains(MERGED) {
        text = text.replace(MERGED, "");
    }
    if text.contains("<br>") {
        text = text.replace("<br>", " ");
    }
    if text.contains("\\|") {
        text = text.replace("\\|", "|");
    }
    let mut out = String::with_capacity(text.len());
    for word in text.split(is_space).filter(|w| !w.is_empty()) {
        if !out.is_empty() {
            out.push(' ');
        }
        out.push_str(word);
    }
    out
}

/// plain에서는 비어 있고 repeated에서는 채워진 칸에 병합 표시를 단다
pub fn mark_merged(plain: &str, repeated: &str) -> String {
    let (before, after) = (lines(plain), lines(repeated));
    if before.len() != after.len() {
        return repeated.to_owned();
    }
    let mut out = String::with_capacity(repeated.len() + repeated.len() / 8);
    for (i, (a, b)) in before.iter().zip(&after).enumerate() {
        if i > 0 {
            out.push('\n');
        }
        if a != b && b.starts_with('|') {
            let (x, y) = (split_row(a), split_row(b));
            if x.len() == y.len() {
                let cells: Vec<String> = x.iter().zip(&y)
                    .map(|(p, q)| if p.is_empty() && !q.is_empty() { format!("{MERGED}{q}") } else { q.to_string() })
                    .collect();
                out.push_str(&markdown_row(&cells));
                continue;
            }
        }
        out.push_str(b);
    }
    out
}

/// 파서가 '-'로 바꾸거나 지운 줄머리 기호를 원문대로 되돌린다
pub fn restore_symbols(marked: &str, parts: &[String], bullets: &str) -> String {
    let mut symbols: HashMap<String, String> = HashMap::new();
    for part in parts {
        let part = part.replace(AUTO, "");
        for line in lines(&part) {
            let key = norm(line);
            if key.chars().filter(|&c| !is_digit(c)).nth(1).is_none() {
                continue; // '△5.6' 같은 수치는 건드리지 않는다
            }
            let head = line.trim_start_matches(is_space);
            let end = head.find(|c| !bullets.contains(c)).unwrap_or(head.len());
            // 기호 뒤에 글자가 있어야 한다. key가 비어 있지 않으므로 항상 있다.
            let symbol = &head[..end];
            let known = symbols.entry(key).or_insert_with(|| symbol.to_owned());
            if known != symbol {
                known.clear(); // 기호가 있는 것과 없는 것이 섞이면 그대로 둔다
            }
        }
    }
    let fix = |text: &str| -> String {
        let Some(symbol) = symbols.get(&norm(text)).filter(|s| !s.is_empty()) else { return text.to_owned() };
        let (keep, rest) = split_head(text);
        let bare = rest.trim_start_matches([' ', '*']);
        if bare.starts_with(symbol.as_str()) { format!("{keep}{rest}") } else { format!("{keep}{symbol} {rest}") }
    };
    let mut out = String::with_capacity(marked.len() + marked.len() / 16);
    for line in lines(marked) {
        if !line.starts_with('|') {
            out.push_str(&fix(line));
        } else if is_separator(line) {
            out.push_str(line);
        } else {
            let cells: Vec<String> = split_row(line).iter().map(|c| {
                let mut text = String::new();
                if c.starts_with(MERGED) {
                    text.push(MERGED);
                }
                for (i, x) in c.trim_start_matches(MERGED).split("<br>").enumerate() {
                    if i > 0 {
                        text.push_str("<br>");
                    }
                    text.push_str(&fix(x));
                }
                text
            }).collect();
            out.push_str(&markdown_row(&cells));
        }
        out.push('\n');
    }
    if out.is_empty() { "\n".into() } else { out }
}

/// (남길 앞부분, '- '를 뗀 나머지). `(\s*(?:#+\s+|>\s+)?(?:\*\*)?)(?:[-•]\s+)?`
fn split_head(text: &str) -> (&str, &str) {
    let skip = |s: &str| s.len() - s.trim_start_matches(is_space).len();
    let mut at = skip(text);
    let rest = &text[at..];
    let mark = match rest.as_bytes().first() {
        Some(b'#') => rest.len() - rest.trim_start_matches('#').len(),
        Some(b'>') => 1,
        _ => 0,
    };
    if mark > 0 {
        let space = skip(&rest[mark..]);
        if space > 0 {
            at += mark + space;
        }
    }
    if text[at..].starts_with("**") {
        at += 2;
    }
    let rest = &text[at..];
    if let Some(after) = rest.strip_prefix(['-', '•']) {
        let space = skip(after);
        if space > 0 {
            return (&text[..at], &after[space..]);
        }
    }
    (&text[..at], rest)
}

/// 숫자 하나만 든 칸인지. 파이썬 `parse_number`가 값을 돌려주는 것과 같다.
pub fn is_number(text: &str) -> bool {
    static NUMBER: LazyLock<Regex> = LazyLock::new(|| Regex::new(
        r"^([△▲+\-−–]?)\s*(\d{1,3}(?:,\d{3})+|0|[1-9]\d*)(\.\d+)?\s*(%p?|℃|°C|[㎡㎥㎞㎝㎜㎏]|[가-힣]{1,4}|[A-Za-z]{1,4})?$",
    ).unwrap());
    let text = text.replace(MERGED, "");
    let text = strip(&text);
    // 대부분의 글 칸은 첫 글자에서 걸러진다
    text.starts_with(|c| is_digit(c) || "△▲+-−–".contains(c)) && NUMBER.is_match(text)
}
