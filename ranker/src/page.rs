// Words come from the native page and verified dictionary repairs. Neither the
// pinyin, application, nor personal dictionary crosses this process boundary.
use super::*;
use std::collections::{hash_map::RandomState, VecDeque};
use std::hash::BuildHasher;
use std::os::{fd::FromRawFd, unix::net::UnixDatagram};
use std::sync::mpsc::{sync_channel, Receiver, SyncSender};
use std::thread;
use std::time::Duration;

// Both passes read the same weights. Use one persistent auxiliary thread for the
// neutral reading so typing never has to wait for two serial forward passes.
struct Neutral {
    jobs: SyncSender<Option<(String, Vec<String>)>>,
    result: Receiver<Vec<f32>>,
}
impl Neutral {
    fn new(model: Arc<SentenceModel>) -> io::Result<Self> {
        let (jobs, pending) = sync_channel::<Option<(String, Vec<String>)>>(1);
        let (done, result) = sync_channel(1);
        thread::Builder::new()
            .name("neutral".into())
            .spawn(move || {
                let mut ranker = Reranker::new(model.clone());
                while let Ok(job) = pending.recv() {
                    let Some((prefix, words)) = job else {
                        ranker = Reranker::new(model.clone());
                        continue;
                    };
                    let words: Vec<_> = words.iter().map(String::as_str).collect();
                    let values = ranker.log_probabilities(&prefix, &words);
                    if done.send(values).is_err() {
                        break;
                    }
                }
            })?;
        Ok(Self { jobs, result })
    }
}

struct PageScorer {
    contextual: Reranker,
    hashes: RandomState,
    recent: VecDeque<(u64, Instant, String)>,
}

// Alternate sentences and native partial conversions have different
// prefixes. Overlap them instead of paying for two serial model runs.
// Only the inference scratch space is per thread. All weights are shared.
struct Contrast {
    jobs: SyncSender<Option<String>>,
    results: Receiver<Option<String>>,
}

impl Contrast {
    fn new(model: Arc<SentenceModel>) -> io::Result<Self> {
        let baseline = Neutral::new(model.clone())?;
        let (jobs, next) = sync_channel::<Option<String>>(1);
        let (done, results) = sync_channel(1);
        thread::Builder::new()
            .name("sentence".into())
            .spawn(move || {
                let mut state = None;
                while let Ok(request) = next.recv() {
                    let Some(text) = request else {
                        state = None;
                        let _ = baseline.jobs.send(None);
                        continue;
                    };
                    let scorer = state.get_or_insert_with(|| PageScorer::new(&model));
                    if done.send(scorer.response(&baseline, &text)).is_err() {
                        break;
                    }
                }
            })?;
        Ok(Self { jobs, results })
    }
}

impl PageScorer {
    fn new(model: &Arc<SentenceModel>) -> Self {
        Self {
            contextual: Reranker::new(model.clone()),
            hashes: RandomState::new(),
            recent: VecDeque::new(),
        }
    }

    fn response(&mut self, neutral: &Neutral, request: &str) -> Option<String> {
        let (serial, page) = request.split_once('\t')?;
        let id = serial.parse::<u64>().ok()?;
        // Backspace and returning to a previous page should be immediate.
        // Cache just scores and a session-local fingerprint, never raw text.
        let key = self.hashes.hash_one(page);
        if let Some((_, _, result)) = self
            .recent
            .iter()
            .find(|(k, t, _)| *k == key && t.elapsed() < Duration::from_secs(2))
        {
            return Some(format!("{id}{result}"));
        }
        let mut fields = page.split('\t');
        let prefix = fields.next()?;
        let words: Vec<_> = fields.collect();
        if prefix.chars().count() > 16
            || !(2..=10).contains(&words.len())
            || !words.iter().all(|w| {
                (1..=24).contains(&w.chars().count())
                    && w.chars().all(|c| ('一'..='鿿').contains(&c))
            })
        {
            return None;
        }
        // Spend time on the part where the alternatives diverge. Most menus
        // (single characters and two or three character words) fit in full.
        let mut common = 0;
        let shortest = words.iter().map(|w| w.len()).min()?;
        const BUDGET: usize = 28 * 3;
        if words.iter().map(|w| w.len()).sum::<usize>() > BUDGET {
            while common + 3 < shortest
                && words
                    .iter()
                    .all(|w| w[common..common + 3] == words[0][common..common + 3])
            {
                common += 3;
            }
        }
        let mut limit = words.iter().map(|w| w.len() - common).max()?;
        // Share spare space from short alternatives with longer phrases.
        // Charge the common prefix only once, and keep at least two Han per item.
        while limit > 6
            && common
                + words
                    .iter()
                    .map(|w| limit.min(w.len() - common))
                    .sum::<usize>()
                > BUDGET
        {
            limit -= 3;
        }
        let spans: Vec<_> = words
            .iter()
            .map(|w| &w[common..w.len().min(common + limit)])
            .collect();
        let start = &words[0][..common];
        let comp = if prefix.is_empty() {
            self.contextual.log_probabilities(start, &spans)
        } else {
            let job = (
                start.to_string(),
                spans.iter().map(|w| w.to_string()).collect(),
            );
            neutral.jobs.send(Some(job)).ok()?;
            self.contextual
                .log_probabilities(&format!("{prefix}{start}"), &spans)
        };
        let baseline = if prefix.is_empty() {
            &comp
        } else {
            &neutral.result.recv().ok()?
        };
        let mut response = String::new();
        for (a, b) in comp.iter().zip(baseline) {
            if !a.is_finite() || !b.is_finite() {
                return None;
            }
            response.push_str(&format!("\t{a:.5}:{b:.5}"));
        }
        if self.recent.len() >= 6 {
            self.recent.pop_front();
        }
        self.recent
            .push_back((key, Instant::now(), response.clone()));
        Some(format!("{id}{response}"))
    }
}

pub fn run(model: Arc<SentenceModel>) -> io::Result<()> {
    // Private connected SOCK_SEQPACKET on stdin, inherited from service/worker.py.
    let socket = unsafe { UnixDatagram::from_raw_fd(0) };
    let mut buf = [0u8; 2048];
    let neutral = Neutral::new(model.clone())?;
    let sentences = Contrast::new(model.clone())?;
    let mut scorer = None;
    loop {
        buf.fill(0);
        let n = match socket.recv(&mut buf) {
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e)
                if matches!(
                    e.kind(),
                    io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut
                ) =>
            {
                scorer = None;
                let _ = neutral.jobs.send(None);
                let _ = sentences.jobs.send(None);
                socket.set_read_timeout(None)?;
                continue;
            }
            Err(e) if e.kind() == io::ErrorKind::ConnectionReset => return Ok(()),
            value => value?,
        };
        if n == 0 {
            return Ok(());
        }
        let Ok(request) = std::str::from_utf8(&buf[..n]) else {
            continue;
        };
        if request == "!" {
            scorer = None;
            let _ = neutral.jobs.send(None);
            let _ = sentences.jobs.send(None);
            socket.set_read_timeout(None)?;
            continue;
        }
        if scorer.is_none() {
            socket.set_read_timeout(Some(Duration::from_secs(2)))?;
        }
        let state = scorer.get_or_insert_with(|| PageScorer::new(&model));
        // A second, bounded comparison scores whole-input alternatives on
        // the same model. Its shared sentence prefix is already factored out.
        let (menu, contrast) = request
            .split_once('\x1e')
            .map_or((request, None), |(a, b)| (a, Some(b)));
        let queued = contrast.is_some_and(|text| sentences.jobs.send(Some(text.into())).is_ok());
        let answer = state.response(&neutral, menu);
        // Drain the paired result even if the native request is malformed.
        let other = if queued {
            sentences.results.recv().ok().flatten()
        } else {
            None
        };
        if let Some(mut response) = answer {
            if let Some(other) = other {
                response.push('\x1e');
                response.push_str(&other);
            }
            if let Err(e) = socket.send(response.as_bytes()) {
                return match e.kind() {
                    io::ErrorKind::BrokenPipe | io::ErrorKind::ConnectionReset => Ok(()),
                    _ => Err(e),
                };
            }
        }
    }
}
