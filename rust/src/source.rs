//! 변환기를 거치지 않고 원본 파일에서 문단을 읽는다.
use crate::text::{strip, AUTO};
use flate2::read::DeflateDecoder;
use roxmltree::{Document, Node};
use std::fs::File;
use std::io::{BufReader, Read};

pub type Error = Box<dyn std::error::Error + Send + Sync>;
/// (구역, 종류, 원본 문단 번호, 문단 글자)
pub type Unit = (u32, &'static str, Vec<u32>, Vec<String>);
type Part = (u32, String);

/// 문단을 읽는 순서대로 모은다. 각주와 머리말은 본문을 끊지 않도록 끝에 둔다.
struct Collector {
    section: u32,
    body: Vec<Unit>,
    tail: Vec<Unit>,
}

impl Collector {
    fn new(section: u32) -> Self {
        Self { section, body: vec![], tail: vec![] }
    }

    fn add(&mut self, kind: &'static str, found: Vec<Part>) {
        let (numbers, parts): (Vec<_>, Vec<_>) = found.into_iter().filter(|(_, t)| !strip(t).is_empty()).unzip();
        if !parts.is_empty() {
            let target = if matches!(kind, "note" | "header") { &mut self.tail } else { &mut self.body };
            target.push((self.section, kind, numbers, parts));
        }
    }

    fn finish(mut self) -> Vec<Unit> {
        self.body.append(&mut self.tail);
        self.body
    }
}

// ---------------------------------------------------------------- HWPX

pub fn hwpx(path: &str) -> Result<Vec<Unit>, Error> {
    let mut archive = zip::ZipArchive::new(BufReader::new(File::open(path)?))?;
    let mut names: Vec<(u32, String)> = archive.file_names().filter_map(|n| {
        let digits = n.strip_prefix("Contents/section")?.strip_suffix(".xml")?;
        (!digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit())).then(|| Some((digits.parse().ok()?, n.to_owned())))?
    }).collect();
    names.sort();
    let mut units = vec![];
    for (section, name) in names {
        let mut xml = String::new();
        archive.by_name(&name)?.read_to_string(&mut xml)?;
        let document = Document::parse(xml.trim_start_matches('\u{feff}'))?;
        // 노드마다 문단 번호를 적어 둔다. 빈 문단과 표 안 문단도 센다.
        let mut numbers = vec![0u32; 0];
        let mut count = 0;
        for node in document.descendants() {
            let id = node.id().get_usize();
            if numbers.len() <= id {
                numbers.resize(id + 1, 0);
            }
            if is(node, "p") {
                count += 1;
                numbers[id] = count;
            }
        }
        let mut out = Collector::new(section);
        for node in document.root_element().children().filter(|&n| is(n, "p")) {
            hwpx_paragraph(node, &numbers, &mut out, None);
        }
        units.extend(out.finish());
    }
    Ok(units)
}

fn is(node: Node, name: &str) -> bool {
    node.is_element() && node.tag_name().name() == name
}

/// 첫 하위 요소 앞까지의 글자
fn leading<'a>(node: Node<'a, '_>) -> impl Iterator<Item = &'a str> {
    let parts: Vec<&'a str> = node.children().take_while(|n| !n.is_element()).filter(|n| n.is_text())
        .filter_map(|n| n.text()).collect();
    parts.into_iter()
}

fn container(name: &str) -> Option<&'static str> {
    match name {
        "tbl" => Some("table"),
        "footNote" | "endNote" => Some("note"),
        "header" | "footer" => Some("header"),
        _ => None,
    }
}

fn walk<'a, 'i>(node: Node<'a, 'i>, text: &mut String, nested: &mut Vec<Node<'a, 'i>>) {
    for child in node.children().filter(|n| n.is_element()) {
        match child.tag_name().name() {
            "t" => {
                for part in child.children() {
                    if part.is_text() {
                        text.push_str(part.text().unwrap_or(""));
                    } else if part.is_element() {
                        match part.tag_name().name() {
                            "lineBreak" => text.push('\n'),
                            "tab" => text.push('\t'),
                            "nbSpace" | "fwSpace" => text.push(' '),
                            "hyphen" => text.push('-'),
                            _ => text.extend(leading(part)),
                        }
                    }
                }
            }
            "autoNum" => {
                if child.attribute("numType") != Some("PAGE") {
                    let style = child.children().find(|&n| is(n, "autoNumFormat"));
                    let get = |k| style.and_then(|s| s.attribute(k)).unwrap_or("");
                    text.push(AUTO);
                    text.push_str(get("prefixChar"));
                    text.push_str(child.attribute("num").unwrap_or(""));
                    text.push_str(get("suffixChar"));
                    text.push(AUTO);
                }
            }
            "mainText" => text.extend(leading(child)),
            "hiddenComment" | "fieldBegin" | "subText" => {} // 숨은 설명, 누름틀 안내문
            "drawText" | "caption" => nested.push(child),
            name if container(name).is_some() => nested.push(child),
            _ => walk(child, text, nested),
        }
    }
}

/// 바로 아래 문단들. 문단 안의 표나 글상자는 그 문단이 처리한다.
fn paragraphs<'a, 'i>(node: Node<'a, 'i>, found: &mut Vec<Node<'a, 'i>>) {
    for child in node.children().filter(|n| n.is_element()) {
        if child.tag_name().name() == "p" { found.push(child) } else { paragraphs(child, found) }
    }
}

fn hwpx_paragraph(p: Node, numbers: &[u32], out: &mut Collector, mut parts: Option<&mut Vec<Part>>) {
    let (mut text, mut nested) = (String::new(), vec![]);
    walk(p, &mut text, &mut nested);
    let number = numbers[p.id().get_usize()];
    match parts.as_deref_mut() {
        Some(parts) => parts.push((number, text)),
        None => out.add("text", vec![(number, text)]),
    }
    for node in nested {
        let mut children = vec![];
        paragraphs(node, &mut children);
        let kind = container(node.tag_name().name());
        match (parts.as_deref_mut(), kind) {
            (Some(parts), _) => children.into_iter().for_each(|c| hwpx_paragraph(c, numbers, out, Some(parts))),
            (None, Some(kind)) => {
                let mut inner = vec![];
                children.into_iter().for_each(|c| hwpx_paragraph(c, numbers, out, Some(&mut inner)));
                out.add(kind, inner);
            }
            (None, None) => children.into_iter().for_each(|c| hwpx_paragraph(c, numbers, out, None)),
        }
    }
}

// ---------------------------------------------------------------- HWP 5.0

struct Record {
    tag: u32,
    start: usize,
    end: usize,
    children: Vec<usize>,
    number: u32,
}

pub fn hwp_section(section: u32, data: &[u8], compressed: bool) -> Result<Vec<Unit>, Error> {
    let mut buffer = vec![];
    let data = if compressed {
        DeflateDecoder::new(data).read_to_end(&mut buffer)?;
        &buffer[..]
    } else {
        data
    };
    let word = |at: usize| data.get(at..at + 4).map(|b| u32::from_le_bytes(b.try_into().unwrap()));
    // 레코드를 단계(level)에 따라 트리로 만든다
    let (mut records, mut top): (Vec<Record>, Vec<usize>) = (vec![], vec![]);
    let mut stack: Vec<(u32, usize)> = vec![];
    let (mut pos, mut number) = (0, 0);
    while let Some(head) = word(pos) {
        let (tag, level, mut size) = (head & 0x3FF, head >> 10 & 0x3FF, (head >> 20) as usize);
        pos += 4;
        if size == 0xFFF {
            size = word(pos).ok_or("레코드 길이가 잘림")? as usize; // 긴 레코드는 길이를 따로 적는다
            pos += 4;
        }
        number += u32::from(tag == 66);
        let end = pos.saturating_add(size).min(data.len());
        let id = records.len();
        records.push(Record { tag, start: pos.min(end), end, children: vec![], number });
        pos = pos.saturating_add(size);
        while stack.last().is_some_and(|&(l, _)| l >= level) {
            stack.pop();
        }
        match stack.last() {
            Some(&(_, parent)) => records[parent].children.push(id),
            None => top.push(id),
        }
        stack.push((level, id));
    }
    let mut out = Collector::new(section);
    for id in top {
        if records[id].tag == 66 {
            hwp_paragraph(id, &records, data, &mut out, None);
        }
    }
    Ok(out.finish())
}

fn utf16(bytes: &[u8]) -> String {
    let units = bytes.chunks_exact(2).map(|b| u16::from_le_bytes([b[0], b[1]]));
    char::decode_utf16(units).filter_map(Result::ok).collect()
}

fn hwp_paragraph(id: usize, records: &[Record], data: &[u8], out: &mut Collector, mut parts: Option<&mut Vec<Part>>) {
    let record = &records[id];
    let bytes = |id: usize| &data[records[id].start..records[id].end];
    let controls: Vec<usize> = record.children.iter().copied().filter(|&c| records[c].tag == 71).collect();
    let body = record.children.iter().copied().find(|&c| records[c].tag == 67).map_or(&[][..], bytes);
    let (mut text, mut i, mut start, mut order) = (String::new(), 0, 0, 0);
    while i + 1 < body.len() {
        let code = u16::from_le_bytes([body[i], body[i + 1]]);
        if code >= 32 {
            i += 2;
            continue;
        }
        text.push_str(&utf16(&body[start..i]));
        if matches!(code, 0 | 10 | 13 | 24..) {
            match code {
                10 => text.push('\n'),
                24 => text.push('-'),
                30 | 31 => text.push(' '),
                _ => {}
            }
            i += 2;
            start = i;
            continue;
        }
        i += 16; // 표, 그림, 번호 등의 위치 표시
        start = i;
        if code == 9 {
            text.push('\t');
        } else if matches!(code, 1..=3 | 11 | 12 | 14..=18 | 21..=23) {
            // 컨트롤 레코드와 순서가 같다
            if let Some(&c) = controls.get(order) {
                text.push_str(&inline(bytes(c)));
            }
            order += 1;
        }
    }
    if start < body.len() {
        text.push_str(&utf16(&body[start..body.len() & !1]));
    }
    match parts.as_deref_mut() {
        Some(parts) => parts.push((record.number, text)),
        None => out.add("text", vec![(record.number, text)]),
    }
    for control in controls {
        let kind = match bytes(control).get(..4) {
            Some(b"tmct") => continue, // 숨은 설명
            Some(b" lbt") => Some("table"),
            Some(b"  nf" | b"  ne") => Some("note"),
            Some(b"daeh" | b"toof") => Some("header"),
            _ => None,
        };
        let mut children = vec![];
        hwp_children(control, records, &mut children);
        match (parts.as_deref_mut(), kind) {
            (Some(parts), _) => children.into_iter().for_each(|c| hwp_paragraph(c, records, data, out, Some(parts))),
            (None, Some(kind)) => {
                let mut inner = vec![];
                children.into_iter().for_each(|c| hwp_paragraph(c, records, data, out, Some(&mut inner)));
                out.add(kind, inner);
            }
            (None, None) => children.into_iter().for_each(|c| hwp_paragraph(c, records, data, out, None)),
        }
    }
}

fn hwp_children(id: usize, records: &[Record], found: &mut Vec<usize>) {
    for &child in &records[id].children {
        if records[child].tag == 66 { found.push(child) } else { hwp_children(child, records, found) }
    }
}

/// 문장 안에 글자로 보이는 컨트롤: 자동 번호, 덧말
fn inline(body: &[u8]) -> String {
    match body.get(..4) {
        Some(b"onta") if body.len() >= 16 && body[4] & 0xF != 0 => {
            let number = u16::from_le_bytes([body[8], body[9]]);
            format!("{AUTO}{}{number}{}{AUTO}", utf16(&body[12..14]), utf16(&body[14..16])).replace('\0', "")
        }
        Some(b"tudt") if body.len() >= 6 => {
            let end = (6 + 2 * u16::from_le_bytes([body[4], body[5]]) as usize).min(body.len());
            utf16(&body[6..end])
        }
        _ => String::new(),
    }
}
