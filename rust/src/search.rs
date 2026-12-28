//! 두 글자 단위 BM25 색인. 파이썬 쪽 `_BM25`, `Index`와 결과가 같아야 한다.
use crate::text::is_digit;
use std::collections::HashMap;

const K: f64 = 1.2;
const B: f64 = 0.75;

fn class(c: char) -> u8 {
    match c {
        '가'..='힣' => 1,
        'a'..='z' => 2,
        _ if is_digit(c) => 3,
        _ => 0,
    }
}

/// 한글, 영문, 숫자를 따로 끊어 두 글자씩 자른 것. 한 글자짜리는 (글자, 0).
fn terms(text: &str, mut each: impl FnMut((char, char))) {
    let (mut kind, mut last, mut length) = (0, '\0', 0);
    for c in text.chars().flat_map(char::to_lowercase).chain(['\0']) {
        let now = class(c);
        if now != 0 && now == kind {
            each((last, c));
            length += 1;
        } else {
            if kind != 0 && length == 1 {
                each((last, '\0'));
            }
            length = 1;
        }
        (kind, last) = (now, c);
    }
}

#[derive(Default)]
struct Bm25 {
    found: HashMap<(char, char), Vec<(u32, f64)>>,
    count: usize,
}

impl Bm25 {
    fn new(texts: impl Iterator<Item = impl AsRef<str>>) -> Self {
        let (mut found, mut sizes) = (HashMap::<_, Vec<(u32, f64)>>::new(), vec![]);
        for (i, text) in texts.enumerate() {
            let mut size = 0;
            terms(text.as_ref(), |t| {
                size += 1;
                let hits = found.entry(t).or_default();
                match hits.last_mut() {
                    Some((last, n)) if *last == i as u32 => *n += 1.0,
                    _ => hits.push((i as u32, 1.0)),
                }
            });
            sizes.push(size as f64);
        }
        let average = sizes.iter().sum::<f64>() / sizes.len().max(1) as f64;
        // 질문과 상관없는 계산은 미리 해 둔다
        for hits in found.values_mut() {
            let weight = (1.0 + (sizes.len() as f64 - hits.len() as f64 + 0.5) / (hits.len() as f64 + 0.5)).ln();
            for (i, n) in hits {
                *n = weight * *n * (K + 1.0) / (*n + K * (1.0 - B + B * sizes[*i as usize] / average));
            }
        }
        Self { found, count: sizes.len() }
    }

    fn scores(&self, query: &str) -> Vec<f64> {
        let (mut points, mut seen) = (vec![0.0; self.count], vec![]);
        terms(query, |t| if !seen.contains(&t) { seen.push(t) });
        for t in &seen {
            for &(i, value) in self.found.get(t).into_iter().flatten() {
                points[i as usize] += value;
            }
        }
        points
    }
}

/// 점수가 있는 것만 높은 순서로 top개. 같으면 앞의 것이 먼저다.
fn ranked(points: &[f64], top: usize) -> Vec<u32> {
    let higher = |a: &u32, b: &u32| points[*b as usize].total_cmp(&points[*a as usize]).then(a.cmp(b));
    let mut order: Vec<u32> = (0..points.len() as u32).filter(|&i| points[i as usize] > 0.0).collect();
    if top < order.len() {
        order.select_nth_unstable_by(top, higher);
        order.truncate(top);
    }
    order.sort_unstable_by(higher);
    order
}

pub struct Part {
    pub chunk: u32,
    pub head: String,
    pub body: String,
}

pub struct Index {
    whole: Bm25,
    part: Bm25,
    sizes: Vec<(u32, usize, usize)>, // (청크 번호, 머리 글자 수, 본문 글자 수)
}

impl Index {
    pub fn new(chunks: Vec<String>, parts: Vec<Part>) -> Self {
        Self {
            whole: Bm25::new(chunks.iter()),
            part: Bm25::new(parts.iter().map(|p| format!("{}\n{}", p.head, p.body))),
            sizes: parts.iter().map(|p| (p.chunk, p.head.chars().count(), p.body.chars().count())).collect(),
        }
    }

    pub fn chunks(&self, query: &str, top: usize) -> Vec<u32> {
        ranked(&self.whole.scores(query), top)
    }

    /// 표의 행 단위로 골라 (청크 번호, 조각 번호들)로 묶는다
    pub fn rows(&self, query: &str, max_chars: usize) -> Vec<(u32, Vec<u32>)> {
        let whole = self.whole.scores(query);
        let mut points = self.part.scores(query);
        for (x, size) in points.iter_mut().zip(&self.sizes) {
            *x += whole[size.0 as usize];
        }
        let (mut picked, mut place): (Vec<(u32, Vec<u32>)>, HashMap<u32, usize>) = Default::default();
        let mut used = 0;
        for n in ranked(&points, usize::MAX) {
            let (chunk, head, body) = self.sizes[n as usize];
            let known = place.get(&chunk).copied();
            let size = body + 1 + if known.is_some() { 0 } else { head };
            if used + size > max_chars {
                if used * 5 > max_chars * 4 {
                    break;
                }
                continue;
            }
            match known {
                Some(at) => picked[at].1.push(n),
                None => {
                    place.insert(chunk, picked.len());
                    picked.push((chunk, vec![n]));
                }
            }
            used += size;
        }
        picked.iter_mut().for_each(|(_, rows)| rows.sort());
        picked
    }
}
