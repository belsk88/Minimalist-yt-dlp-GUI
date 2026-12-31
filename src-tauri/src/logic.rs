//! Lógica pura (sem dependências externas): montagem do formato do yt-dlp,
//! formatação de textos e leitura da saída de progresso do yt-dlp.

/// Prefere vídeo H.264 e áudio AAC já prontos (sem reconverter), com alternativas.
pub fn build_format(height: Option<u32>) -> String {
    let h = match height {
        Some(v) => format!("[height<={v}]"),
        None => String::new(),
    };
    format!(
        "bv*{h}[vcodec^=avc1]+ba[acodec^=mp4a]/bv*{h}[vcodec^=avc1]+ba/b{h}[ext=mp4]/bv*{h}+ba/b{h}"
    )
}

/// Converte o nome da qualidade escolhida na interface em altura máxima.
pub fn quality_height(q: &str) -> Option<u32> {
    match q {
        "1080p" => Some(1080),
        "720p" => Some(720),
        "480p" => Some(480),
        "360p" => Some(360),
        _ => None,
    }
}

pub fn fmt_duration(secs: u64) -> String {
    let h = secs / 3600;
    let m = (secs % 3600) / 60;
    let s = secs % 60;
    if h > 0 {
        format!("{h}:{m:02}:{s:02}")
    } else {
        format!("{m}:{s:02}")
    }
}

pub fn fmt_speed(bytes_per_sec: f64) -> String {
    format!("{:.1}MiB/s", bytes_per_sec / 1_048_576.0)
}

pub fn fmt_eta(seconds: f64) -> String {
    let t = if seconds.is_finite() && seconds > 0.0 { seconds as u64 } else { 0 };
    format!("{:02}:{:02}", t / 60, t % 60)
}

/// Eventos que a interface entende.
#[derive(Debug, PartialEq)]
pub enum Ev {
    Item { i: u32, n: u32 },
    Progress { pct: f64, speed: String, eta: String },
    Post,
}

/// Estado para calcular o progresso total (vídeo + áudio, vários itens de playlist).
#[derive(Debug)]
pub struct ParseState {
    pub n: u32,     // quantos fluxos (ex.: vídeo+áudio = 2)
    pub si: i32,    // índice do fluxo atual
    pub item: u32,  // item atual da playlist
    pub items: u32, // total de itens
}

impl ParseState {
    pub fn new() -> Self {
        ParseState { n: 1, si: -1, item: 1, items: 1 }
    }
}

impl Default for ParseState {
    fn default() -> Self {
        Self::new()
    }
}

/// Devolve o item que vem logo depois de `key` (ex.: depois de "at" vem a velocidade).
fn after<'a>(toks: &[&'a str], key: &str) -> Option<&'a str> {
    toks.iter()
        .position(|t| *t == key)
        .and_then(|i| toks.get(i + 1))
        .copied()
}

/// Interpreta uma linha da saída do yt-dlp e devolve os eventos correspondentes.
pub fn parse_line(line: &str, st: &mut ParseState) -> Vec<Ev> {
    let mut evs = Vec::new();

    // "[download] Downloading item 2 of 10"
    if let Some(rest) = line.strip_prefix("[download] Downloading ") {
        let mut it = rest.split_whitespace();
        let kind = it.next();
        if kind == Some("item") || kind == Some("video") {
            let i = it.next().and_then(|v| v.parse::<u32>().ok());
            let of = it.next();
            let n = it.next().and_then(|v| v.parse::<u32>().ok());
            if let (Some(i), Some("of"), Some(n)) = (i, of, n) {
                st.item = i;
                st.items = n.max(1);
                st.n = 1;
                st.si = -1;
                evs.push(Ev::Item { i, n: st.items });
                return evs;
            }
        }
    }

    // "[info] abc: Downloading 1 format(s): 137+140"
    if line.contains("Downloading") {
        if let Some(pos) = line.find("format(s):") {
            let spec = line[pos + "format(s):".len()..]
                .split_whitespace()
                .next()
                .unwrap_or("");
            st.n = spec.matches('+').count() as u32 + 1;
            st.si = -1;
            return evs;
        }
    }

    // "[download] Destination: arquivo.f137.mp4"
    if line.starts_with("[download] Destination:") {
        st.si += 1;
        return evs;
    }

    // "[download]  45.3% of 10.00MiB at 2.00MiB/s ETA 00:03"
    if let Some(rest) = line.strip_prefix("[download]") {
        let toks: Vec<&str> = rest.split_whitespace().collect();
        if let Some(first) = toks.first() {
            if let Some(p) = first.strip_suffix('%') {
                if let Ok(pct) = p.parse::<f64>() {
                    let speed = after(&toks, "at")
                        .filter(|t| t.ends_with("/s"))
                        .unwrap_or("")
                        .to_string();
                    let eta = after(&toks, "ETA").unwrap_or("").to_string();

                    let stream = (st.si.max(0) as f64 + pct / 100.0) / st.n.max(1) as f64;
                    let overall = ((st.item.saturating_sub(1)) as f64 + stream)
                        / st.items.max(1) as f64
                        * 100.0;
                    evs.push(Ev::Progress {
                        pct: (overall * 100.0).round() / 100.0,
                        speed,
                        eta,
                    });
                    return evs;
                }
            }
        }
    }

    // Pós-processamento: juntar áudio/vídeo, converter, extrair áudio...
    const POST: [&str; 5] =
        ["[Merger]", "[VideoConvertor]", "[ExtractAudio]", "[VideoRemuxer]", "[Fixup"];
    if POST.iter().any(|p| line.starts_with(p)) {
        evs.push(Ev::Post);
    }
    evs
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn formato_com_limite_de_altura() {
        let f = build_format(Some(720));
        assert!(f.starts_with("bv*[height<=720][vcodec^=avc1]+ba[acodec^=mp4a]/"));
        assert!(f.ends_with("/bv*[height<=720]+ba/b[height<=720]"));
        assert!(!build_format(None).contains("height"));
    }

    #[test]
    fn qualidades() {
        assert_eq!(quality_height("720p"), Some(720));
        assert_eq!(quality_height("Melhor"), None);
    }

    #[test]
    fn duracao() {
        assert_eq!(fmt_duration(209), "3:29");
        assert_eq!(fmt_duration(3725), "1:02:05");
    }

    #[test]
    fn progresso_simples() {
        let mut st = ParseState::new();
        let evs = parse_line("[download]  45.3% of 10.00MiB at 2.00MiB/s ETA 00:03", &mut st);
        assert_eq!(
            evs,
            vec![Ev::Progress { pct: 45.3, speed: "2.00MiB/s".into(), eta: "00:03".into() }]
        );
    }

    #[test]
    fn progresso_video_mais_audio() {
        let mut st = ParseState::new();
        parse_line("[info] x: Downloading 1 format(s): 137+140", &mut st);
        assert_eq!(st.n, 2);
        parse_line("[download] Destination: a.f137.mp4", &mut st);
        let v = parse_line("[download] 100% of 10.00MiB in 00:05 at 2.00MiB/s", &mut st);
        assert_eq!(v, vec![Ev::Progress { pct: 50.0, speed: "2.00MiB/s".into(), eta: "".into() }]);
        parse_line("[download] Destination: a.f140.m4a", &mut st);
        let a = parse_line("[download]  50.0% of 3.00MiB at 1.00MiB/s ETA 00:01", &mut st);
        assert_eq!(a, vec![Ev::Progress { pct: 75.0, speed: "1.00MiB/s".into(), eta: "00:01".into() }]);
    }

    #[test]
    fn playlist() {
        let mut st = ParseState::new();
        let e = parse_line("[download] Downloading item 2 of 4", &mut st);
        assert_eq!(e, vec![Ev::Item { i: 2, n: 4 }]);
        let p = parse_line("[download]  50.0% of 3.00MiB at 1.00MiB/s ETA 00:01", &mut st);
        // item 2 de 4, metade do primeiro (e único) fluxo -> (1 + 0.5) / 4 = 37.5%
        assert_eq!(p, vec![Ev::Progress { pct: 37.5, speed: "1.00MiB/s".into(), eta: "00:01".into() }]);
    }

    #[test]
    fn pos_processamento() {
        let mut st = ParseState::new();
        assert_eq!(parse_line("[Merger] Merging formats into \"x.mp4\"", &mut st), vec![Ev::Post]);
        assert_eq!(parse_line("[FixupM4a] Correcting container", &mut st), vec![Ev::Post]);
        assert!(parse_line("[youtube] abc: Downloading webpage", &mut st).is_empty());
    }
}
