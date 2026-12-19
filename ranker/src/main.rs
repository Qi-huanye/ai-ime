// A single CPU worker. The host owns the original menu and deadline.
// No target labels, app names or user dictionary paths cross this boundary.
mod page;
use chinese_ime_lm::{CandidateFacts, Reranker, SentenceModel};
use serde::Deserialize;
use serde_json::json;
use std::{
    env, fs,
    io::{self, BufRead, Write},
    sync::Arc,
    time::Instant,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    prefix: String,
    candidates: Vec<String>,
    reference: bool,
    trusted: bool,
}

fn predict(model: &Arc<SentenceModel>, q: Request) -> Result<serde_json::Value, &'static str> {
    if !(2..=32).contains(&q.candidates.len())
        || q.candidates
            .iter()
            .any(|c| c.is_empty() || c.chars().count() > 32)
        || q.prefix.chars().count() > 64
    {
        return Err("invalid dimensions");
    }
    let start = Instant::now();
    let words: Vec<_> = q.candidates.iter().map(String::as_str).collect();
    // Independent decisions: don't reuse completion or prefix state from a test case.
    let mut ranker = Reranker::new(model.clone());
    let result = if q.reference {
        let winner = ranker.best_where(&q.prefix, &words, |i| CandidateFacts {
            answers_key: true,
            trusted_dictionary_hit: i == 0 && q.trusted,
        });
        json!({"winner":winner.unwrap_or(0)})
    } else {
        let scores = ranker.log_probabilities(&q.prefix, &words);
        if !scores.iter().all(|x| x.is_finite()) {
            return Err("invalid score");
        }
        json!({"scores":scores})
    };
    Ok(json!({"prediction":result, "cpu_wall_us":start.elapsed().as_secs_f64()*1e6}))
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let path = env::args_os().nth(1).ok_or("missing model path")?;
    let model = Arc::new(SentenceModel::load(&fs::read(path)?)?);
    if env::args_os().nth(2).as_deref() == Some(std::ffi::OsStr::new("--page")) {
        return Ok(page::run(model)?);
    }
    let mut out = io::stdout().lock();
    writeln!(
        out,
        "{}",
        json!({"ready":true, "context":model.context_length(),"license":model.license()})
    )?;
    out.flush()?;
    for line in io::stdin().lock().lines() {
        let response = serde_json::from_str::<Request>(&line?)
            .map_err(|_| "bad request")
            .and_then(|q| predict(&model, q))
            .unwrap_or_else(|e| json!({"error":e}));
        writeln!(out, "{response}")?;
        out.flush()?;
    }
    Ok(())
}
