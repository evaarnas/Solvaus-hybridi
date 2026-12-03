#![cfg_attr(target_env = "msvc", allow(linker_messages))]

mod gullicube;

use cube_core::{Axis, CubeSize, Move};
use cube_wasm::NativeReductionControl;
use std::ffi::{c_char, c_void, CStr};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Instant;
use tauri::{ipc::Channel, State};

const TEXTURE_RENDER_THRESHOLD: usize = 21;
const MAX_NATIVE_CUBE_SIZE: usize = 1001;

#[repr(C)]
#[derive(Clone, Copy)]
struct RcubeMove {
    face: u8,
    depth: u32,
    turns: i32,
}

type CancellationCheck = unsafe extern "C" fn(*mut c_void) -> bool;
type ProgressObserver = unsafe extern "C" fn(*mut c_void, f64);
type MoveChunkObserver = unsafe extern "C" fn(*mut c_void, *const RcubeMove, usize) -> bool;

struct SolveProgressContext<'a> {
    report: &'a (dyn Fn(f64) + Send + Sync),
    started: Arc<Instant>,
    handoff: Arc<Mutex<Option<u128>>>,
}

struct MoveStreamContext {
    channel: Channel<serde_json::Value>,
    size: usize,
}

unsafe extern "C" fn rcube_report_move_chunk(
    context: *mut c_void,
    moves: *const RcubeMove,
    count: usize,
) -> bool {
    let Some(context) = (unsafe { context.cast::<MoveStreamContext>().as_ref() }) else {
        return false;
    };
    if count == 0 {
        return context
            .channel
            .send(serde_json::json!({ "ready": true }))
            .is_ok();
    }
    if moves.is_null() {
        return false;
    }
    let moves = unsafe { std::slice::from_raw_parts(moves, count) };
    let mut packed = Vec::with_capacity(count);
    for &movement in moves {
        let Ok(converted) = rcube_move_to_core(movement, context.size) else {
            return false;
        };
        let axis = match converted.axis {
            Axis::X => 0u32,
            Axis::Y => 1,
            Axis::Z => 2,
        };
        let turns_code = match converted.turns.rem_euclid(4) {
            1 => 3u32,
            2 => 4,
            3 => 1,
            _ => continue,
        };
        packed.push(converted.layer_start as u32 | (axis << 16) | (turns_code << 18));
    }
    context
        .channel
        .send(serde_json::json!({"moves": packed}))
        .is_ok()
}

unsafe extern "C" fn rcube_report_progress(context: *mut c_void, percent: f64) {
    let Some(context) = (unsafe { context.cast::<SolveProgressContext<'_>>().as_ref() }) else {
        return;
    };
    if percent >= 99.5 {
        let mut handoff = context
            .handoff
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        if handoff.is_none() {
            *handoff = Some(context.started.elapsed().as_millis());
        }
    }
    (context.report)(percent.clamp(0.0, 100.0));
}

extern "C" {
    fn rcube_solve(
        size: u32,
        colors: *const u8,
        color_count: usize,
        is_cancelled: Option<CancellationCheck>,
        cancellation_context: *mut c_void,
        report_progress: Option<ProgressObserver>,
        progress_context: *mut c_void,
        report_moves: Option<MoveChunkObserver>,
        moves_context: *mut c_void,
        fast_center_replay: bool,
        output_moves: *mut *mut RcubeMove,
        output_count: *mut usize,
        error: *mut c_char,
        error_capacity: usize,
    ) -> i32;
    fn rcube_scramble(
        size: u32,
        seed: i32,
        output_moves: *mut *mut RcubeMove,
        output_count: *mut usize,
        error: *mut c_char,
        error_capacity: usize,
    ) -> i32;
    fn rcube_free_moves(moves: *mut RcubeMove);
}

unsafe extern "C" fn rcube_is_cancelled(context: *mut c_void) -> bool {
    let Some(control) = (unsafe { context.cast::<NativeReductionControl>().as_ref() }) else {
        return true;
    };
    !control.should_continue()
}

fn rcube_move_to_core(movement: RcubeMove, n: usize) -> Result<Move, String> {
    let depth = usize::try_from(movement.depth)
        .map_err(|_| "RCube returned an invalid move depth".to_string())?;
    if depth >= n {
        return Err("RCube returned a move outside the cube".to_string());
    }

    let (axis, layer, direction) = match movement.face {
        // RCube and cube_core use opposite positive directions for X and Z.
        0 => (Axis::Z, n - 1 - depth, -1),
        1 => (Axis::X, n - 1 - depth, -1),
        2 => (Axis::Z, depth, 1),
        3 => (Axis::X, depth, 1),
        4 => (Axis::Y, n - 1 - depth, -1),
        5 => (Axis::Y, depth, 1),
        _ => return Err("RCube returned an invalid face".to_string()),
    };
    let turns = movement
        .turns
        .checked_mul(direction)
        .and_then(|turns| i8::try_from(turns).ok())
        .ok_or_else(|| "RCube returned an invalid turn amount".to_string())?;

    Ok(Move::new(axis, layer, layer, turns))
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Solver {
    Rcube,
    Gullicube,
    Competition,
    CompetitionFastest,
}

impl Solver {
    fn parse(name: &str) -> Result<Self, String> {
        match name {
            "rcube" => Ok(Self::Rcube),
            "gullicube" => Ok(Self::Gullicube),
            "competition" => Ok(Self::Competition),
            "competition_fastest" => Ok(Self::CompetitionFastest),
            _ => Err(format!("unknown solver `{name}`")),
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct StoppedSolverProgress {
    pub id: &'static str,
    pub percent: f64,
    pub elapsed_ms: u128,
}

#[derive(Debug, Clone, PartialEq)]
pub struct SolveProgress {
    pub percent: f64,
    pub rcube: Option<f64>,
    pub gullicube: Option<f64>,
    pub stopped: Option<StoppedSolverProgress>,
}

type ProgressFn = dyn Fn(f64) + Send + Sync;
type NativeProgressFn = dyn Fn(SolveProgress) + Send + Sync;

/// One engine's outcome in a (possibly multi-engine) solve.
struct EngineRun {
    id: &'static str,
    name: &'static str,
    label: &'static str,
    moves: Result<Vec<Move>, String>,
    elapsed_ms: u128,
}

fn run_rcube(
    n: usize,
    colors: &[u8],
    control: &NativeReductionControl,
    progress: Option<&ProgressFn>,
) -> EngineRun {
    let started = Instant::now();
    let (moves, handoff_elapsed_ms) =
        rcube_moves(n, colors, control, progress, n > TEXTURE_RENDER_THRESHOLD);
    EngineRun {
        id: "rcube",
        name: "RCube",
        label: "RCube center and edge reduction",
        moves,
        elapsed_ms: handoff_elapsed_ms.unwrap_or_else(|| started.elapsed().as_millis()),
    }
}

fn run_gullicube(
    n: usize,
    colors: &[u8],
    control: &NativeReductionControl,
    progress: Option<&ProgressFn>,
    fast: bool,
) -> EngineRun {
    let started = Instant::now();
    let moves = gullicube::solve(n, colors, control, progress, fast);
    EngineRun {
        id: "gullicube",
        name: "Gullicube",
        label: "Gullicube beam-search reduction",
        moves,
        elapsed_ms: started.elapsed().as_millis(),
    }
}

/// Run the selected engine, or both at once and keep the shorter solution.
fn solve_native(
    n: usize,
    colors: &[u8],
    control: &NativeReductionControl,
    solver: Solver,
    progress: Option<std::sync::Arc<NativeProgressFn>>,
    gullicube_fast: bool,
) -> Result<Vec<u8>, String> {
    let max_n = if solver == Solver::Rcube {
        MAX_NATIVE_CUBE_SIZE
    } else {
        MAX_NATIVE_CUBE_SIZE.min(gullicube::MAX_SIZE)
    };
    if !(4..=max_n).contains(&n) || colors.len() != 6 * n * n {
        return Err("invalid cube size or sticker buffer".to_string());
    }

    let runs = match solver {
        Solver::Rcube => {
            let p = progress.clone();
            let rcube_progress = move |percent: f64| {
                if let Some(p) = &p {
                    p(SolveProgress {
                        percent,
                        rcube: Some(percent),
                        gullicube: None,
                        stopped: None,
                    });
                }
            };
            vec![run_rcube(n, colors, control, Some(&rcube_progress))]
        }
        Solver::Gullicube => {
            let p = progress.clone();
            let gullicube_progress = move |percent: f64| {
                if let Some(p) = &p {
                    p(SolveProgress {
                        percent,
                        rcube: None,
                        gullicube: Some(percent),
                        stopped: None,
                    });
                }
            };
            vec![run_gullicube(
                n,
                colors,
                control,
                Some(&gullicube_progress),
                gullicube_fast,
            )]
        }
        Solver::Competition | Solver::CompetitionFastest => {
            let fastest = solver == Solver::CompetitionFastest;
            // Overall progress is the mean of both engines' progress.
            let lanes = std::sync::Arc::new(Mutex::new([0.0f64; 2]));
            let lane_progress = |lane: usize| {
                let progress = progress.clone();
                let lanes = lanes.clone();
                move |percent: f64| {
                    let mut lanes = lanes.lock().unwrap_or_else(|e| e.into_inner());
                    lanes[lane] = percent;
                    let rcube = lanes[0];
                    let gullicube = lanes[1];
                    let overall = (rcube + gullicube) / 2.0;
                    if let Some(progress) = &progress {
                        progress(SolveProgress {
                            percent: overall,
                            rcube: Some(rcube),
                            gullicube: Some(gullicube),
                            stopped: None,
                        });
                    }
                }
            };
            let (rcube_progress, gullicube_progress) = (lane_progress(0), lane_progress(1));
            if fastest {
                let rcube_control = control.child();
                let gullicube_control = control.child();
                let (tx, rx) = std::sync::mpsc::channel();
                let (runs, frozen_state) = std::thread::scope(|scope| {
                    let tx_rcube = tx.clone();
                    let rcube_worker_control = rcube_control.clone();
                    let rcube_progress = rcube_progress.clone();
                    let rcube = scope.spawn(move || {
                        let run =
                            run_rcube(n, colors, &rcube_worker_control, Some(&rcube_progress));
                        if run.moves.is_ok() {
                            rcube_progress(100.0);
                        }
                        let _ = tx_rcube.send((0usize, run));
                    });
                    let tx_gullicube = tx.clone();
                    let gullicube_worker_control = gullicube_control.clone();
                    let gullicube_progress = gullicube_progress.clone();
                    let gullicube = scope.spawn(move || {
                        let run = run_gullicube(
                            n,
                            colors,
                            &gullicube_worker_control,
                            Some(&gullicube_progress),
                            gullicube_fast,
                        );
                        if run.moves.is_ok() {
                            gullicube_progress(100.0);
                        }
                        let _ = tx_gullicube.send((1usize, run));
                    });
                    drop(tx);
                    let mut completed = Vec::with_capacity(2);
                    let mut frozen_state = None;
                    if let Ok(first) = rx.recv() {
                        let first_succeeded = first.1.moves.is_ok();
                        let first_index = first.0;
                        if first_succeeded {
                            let values = *lanes.lock().unwrap_or_else(|e| e.into_inner());
                            let loser_index = 1 - first_index;
                            let pct = values[loser_index];
                            frozen_state = Some((first_index, pct, first.1.elapsed_ms));
                            if first_index == 0 {
                                gullicube_control.cancel();
                            } else {
                                rcube_control.cancel();
                            }
                            if let Some(progress) = &progress {
                                progress(SolveProgress {
                                    percent: (values[0] + values[1]) / 2.0,
                                    rcube: Some(values[0]),
                                    gullicube: Some(values[1]),
                                    stopped: Some(StoppedSolverProgress {
                                        id: if loser_index == 0 {
                                            "rcube"
                                        } else {
                                            "gullicube"
                                        },
                                        percent: pct,
                                        elapsed_ms: first.1.elapsed_ms,
                                    }),
                                });
                            }
                        }
                        completed.push(first);
                    }
                    if let Ok(second) = rx.recv() {
                        completed.push(second);
                    }
                    let _ = rcube.join();
                    let _ = gullicube.join();
                    (completed, frozen_state)
                });
                let mut runs = runs;
                if let Some((winner, frozen_pct, winner_elapsed)) = frozen_state {
                    let loser_was_cancelled = if winner == 0 {
                        !gullicube_control.should_continue()
                    } else {
                        !rcube_control.should_continue()
                    };
                    if loser_was_cancelled {
                        for (index, run) in &mut runs {
                            if *index != winner && run.moves.is_err() {
                                run.moves = Err(format!(
                                    "fastest_cancelled:{:.0}:{}",
                                    frozen_pct, winner_elapsed
                                ));
                            }
                        }
                    }
                }
                runs.sort_by_key(|(index, _)| *index);
                runs.into_iter().map(|(_, run)| run).collect()
            } else {
                std::thread::scope(|scope| {
                    let gullicube = scope.spawn(|| {
                        let run = run_gullicube(
                            n,
                            colors,
                            control,
                            Some(&gullicube_progress),
                            gullicube_fast,
                        );
                        gullicube_progress(100.0);
                        run
                    });
                    let rcube = run_rcube(n, colors, control, Some(&rcube_progress));
                    rcube_progress(100.0);
                    let gullicube = gullicube.join().unwrap_or_else(|_| EngineRun {
                        id: "gullicube",
                        name: "Gullicube",
                        label: "Gullicube beam-search reduction",
                        moves: Err("Gullicube thread panicked".to_string()),
                        elapsed_ms: 0,
                    });
                    vec![rcube, gullicube]
                })
            }
        }
    };
    encode_runs(n, runs)
}

#[cfg(test)]
fn solve_with_rcube(
    n: usize,
    colors: &[u8],
    control: &NativeReductionControl,
    progress: Option<Box<ProgressFn>>,
) -> Result<Vec<u8>, String> {
    let native_progress = progress.map(|p| {
        let arc_p: std::sync::Arc<NativeProgressFn> =
            std::sync::Arc::new(move |info| p(info.percent));
        arc_p
    });
    solve_native(n, colors, control, Solver::Rcube, native_progress, false)
}

fn rcube_moves(
    n: usize,
    colors: &[u8],
    control: &NativeReductionControl,
    progress: Option<&ProgressFn>,
    fast_center_replay: bool,
) -> (Result<Vec<Move>, String>, Option<u128>) {
    if !(4..=MAX_NATIVE_CUBE_SIZE).contains(&n) || colors.len() != 6 * n * n {
        return (Err("invalid cube size or sticker buffer".to_string()), None);
    }

    let mut raw_moves = std::ptr::null_mut();
    let mut raw_move_count = 0usize;
    let mut error = [0 as c_char; 512];
    let cancellation_context = (control as *const NativeReductionControl)
        .cast_mut()
        .cast::<c_void>();
    let started = Arc::new(Instant::now());
    let handoff_elapsed_ms = Arc::new(Mutex::new(None::<u128>));
    let mut progress_context = progress.map(|report| SolveProgressContext {
        report,
        started: Arc::clone(&started),
        handoff: Arc::clone(&handoff_elapsed_ms),
    });
    let progress_observer = progress_context
        .as_mut()
        .map(|_| rcube_report_progress as ProgressObserver);
    let progress_context_ptr = progress_context
        .as_mut()
        .map_or(std::ptr::null_mut(), |context| {
            (context as *mut SolveProgressContext<'_>).cast::<c_void>()
        });
    let status = unsafe {
        rcube_solve(
            n as u32,
            colors.as_ptr(),
            colors.len(),
            Some(rcube_is_cancelled),
            cancellation_context,
            progress_observer,
            progress_context_ptr,
            None,
            std::ptr::null_mut(),
            fast_center_replay,
            &mut raw_moves,
            &mut raw_move_count,
            error.as_mut_ptr(),
            error.len(),
        )
    };
    if status != 0 {
        let message = unsafe { CStr::from_ptr(error.as_ptr()) }
            .to_string_lossy()
            .into_owned();
        return (
            Err(if message.is_empty() {
                "RCube solve failed".to_string()
            } else {
                message
            }),
            None,
        );
    }

    if raw_move_count > 0 && raw_moves.is_null() {
        return (Err("RCube returned an empty move buffer".to_string()), None);
    }
    let engine_moves = if raw_move_count == 0 {
        Vec::new()
    } else {
        unsafe { std::slice::from_raw_parts(raw_moves, raw_move_count) }.to_vec()
    };
    unsafe { rcube_free_moves(raw_moves) };

    let mut moves = Vec::with_capacity(engine_moves.len());
    for engine_move in engine_moves {
        let movement = match rcube_move_to_core(engine_move, n) {
            Ok(movement) => movement,
            Err(error) => return (Err(error), None),
        };
        if !movement.is_noop() {
            moves.push(movement);
        }
    }
    let handoff = handoff_elapsed_ms
        .lock()
        .unwrap_or_else(|error| error.into_inner())
        .clone();
    (Ok(moves), handoff)
}

fn rcube_moves_stream(
    n: usize,
    colors: &[u8],
    control: &NativeReductionControl,
    progress: Option<&ProgressFn>,
    channel: Channel<serde_json::Value>,
) -> Result<usize, String> {
    if !(4..=MAX_NATIVE_CUBE_SIZE).contains(&n) || colors.len() != 6 * n * n {
        return Err("invalid cube size or sticker buffer".to_string());
    }
    let mut raw_moves = std::ptr::null_mut();
    let mut raw_move_count = 0usize;
    let mut error = [0 as c_char; 512];
    let cancellation_context = (control as *const NativeReductionControl)
        .cast_mut()
        .cast::<c_void>();
    let mut progress_context = progress.map(|report| SolveProgressContext {
        report,
        started: Arc::new(Instant::now()),
        handoff: Arc::new(Mutex::new(None::<u128>)),
    });
    let progress_observer = progress_context
        .as_mut()
        .map(|_| rcube_report_progress as ProgressObserver);
    let progress_context_ptr = progress_context
        .as_mut()
        .map_or(std::ptr::null_mut(), |context| {
            (context as *mut SolveProgressContext<'_>).cast::<c_void>()
        });
    let mut move_context = MoveStreamContext { channel, size: n };
    let status = unsafe {
        rcube_solve(
            n as u32,
            colors.as_ptr(),
            colors.len(),
            Some(rcube_is_cancelled),
            cancellation_context,
            progress_observer,
            progress_context_ptr,
            Some(rcube_report_move_chunk),
            (&mut move_context as *mut MoveStreamContext).cast::<c_void>(),
            n > TEXTURE_RENDER_THRESHOLD,
            &mut raw_moves,
            &mut raw_move_count,
            error.as_mut_ptr(),
            error.len(),
        )
    };
    if status != 0 {
        let message = unsafe { CStr::from_ptr(error.as_ptr()) }
            .to_string_lossy()
            .into_owned();
        return Err(if message.is_empty() {
            "RCube solve failed".to_string()
        } else {
            message
        });
    }
    if !raw_moves.is_null() {
        unsafe { rcube_free_moves(raw_moves) };
    }
    Ok(raw_move_count)
}

/// Pick the shortest successful run and encode it for the frontend. Single-engine
/// results keep the original wire format; multi-engine and Gullicube results add
/// per-engine lane details.
fn encode_runs(n: usize, runs: Vec<EngineRun>) -> Result<Vec<u8>, String> {
    let winner = runs
        .iter()
        .enumerate()
        .filter_map(|(index, run)| run.moves.as_ref().ok().map(|moves| (index, moves.len())))
        .min_by_key(|&(_, len)| len)
        .map(|(index, _)| index);
    let Some(winner) = winner else {
        let errors: Vec<String> = runs
            .iter()
            .filter_map(|run| {
                run.moves
                    .as_ref()
                    .err()
                    .map(|e| format!("{}: {e}", run.name))
            })
            .collect();
        return Err(errors.join("; "));
    };

    let size = CubeSize::new(n).map_err(|error| error.to_string())?;
    let lanes: Vec<serde_json::Value> = runs
        .iter()
        .enumerate()
        .map(|(index, run)| match &run.moves {
            Ok(moves) if runs.len() > 1 => serde_json::json!({
                "id": run.id,
                "pct": 100,
                "moveCount": moves.len(),
                "elapsedMs": run.elapsed_ms,
                "label": format!(
                    "{}: {} moves in {:.1}s{}",
                    run.name,
                    moves.len(),
                    run.elapsed_ms as f64 / 1000.0,
                    if index == winner { "" } else { " — lost" }
                ),
                "solved": true
            }),
            Ok(moves) => serde_json::json!({
                "id": run.id, "pct": 100, "moveCount": moves.len(),
                "elapsedMs": run.elapsed_ms,
                "label": run.label, "solved": true
            }),
            Err(error) => {
                let cancellation = error.strip_prefix("fastest_cancelled:").map(|rest| {
                    let mut parts = rest.split(':');
                    let percent = parts
                        .next()
                        .and_then(|value| value.parse::<u32>().ok())
                        .unwrap_or(0);
                    let elapsed_ms = parts
                        .next()
                        .and_then(|value| value.parse::<u128>().ok())
                        .unwrap_or(run.elapsed_ms);
                    (percent, elapsed_ms)
                });
                let percent = cancellation.map(|(percent, _)| percent).unwrap_or(0);
                let elapsed_ms = cancellation
                    .map(|(_, elapsed_ms)| elapsed_ms)
                    .unwrap_or(run.elapsed_ms);
                let label = if cancellation.is_some() {
                    format!(
                        "{}: stopped at {}% · elapsed {:.1}s",
                        run.name,
                        percent,
                        elapsed_ms as f64 / 1000.0
                    )
                } else {
                    format!("{}: {error}", run.name)
                };
                serde_json::json!({
                    "id": run.id,
                    "pct": percent,
                    "moveCount": 0,
                    "label": label,
                    "solved": false,
                    "stopped": cancellation.is_some(),
                    "elapsedMs": elapsed_ms
                })
            }
        })
        .collect();
    let run = &runs[winner];
    let moves = run.moves.as_ref().map_err(|e| e.clone())?;
    let fastest_cancelled = runs.iter().any(|run| {
        run.moves
            .as_ref()
            .err()
            .is_some_and(|e| e.starts_with("fastest_cancelled:"))
    });
    let elapsed_ms = if runs.len() > 1 && !fastest_cancelled {
        runs.iter().map(|r| r.elapsed_ms).max().unwrap_or(0)
    } else {
        run.elapsed_ms
    };
    let mut json_moves = Vec::new();
    // Packed as layer | axis << 16 | (turns + 2) << 18.
    let mut packed_moves: Vec<u32> = Vec::new();
    let mut notation = Vec::with_capacity(moves.len());
    let move_count = moves.len();
    for &movement in moves {
        if n <= TEXTURE_RENDER_THRESHOLD {
            notation.push(movement.notation(size));
        }
        let axis = match movement.axis {
            Axis::X => 0,
            Axis::Y => 1,
            Axis::Z => 2,
        };
        let (quarter_turns, direction) = match movement.turns.rem_euclid(4) {
            1 => (1, 1),
            2 => (2, 1),
            3 => (1, -1),
            _ => (0, 1),
        };
        for _ in 0..quarter_turns {
            if n <= TEXTURE_RENDER_THRESHOLD {
                json_moves.push(serde_json::json!({
                    "axis": axis,
                    "layer": movement.layer_start,
                    "dir": direction
                }));
            }
        }
        if n > TEXTURE_RENDER_THRESHOLD {
            let turns_code: u32 = match movement.turns.rem_euclid(4) {
                1 => 3,
                2 => 4,
                _ => 1,
            };
            packed_moves.push(movement.layer_start as u32 | (axis as u32) << 16 | turns_code << 18);
        }
    }

    let winner_name = run.id;
    let lanes_json = serde_json::Value::Array(lanes);
    // Large solves ship as raw bytes: serializing millions of moves as JSON and
    // parsing them again in the webview dominated the wait after the solve.
    // Multi-lane details trail the packed moves as a UTF-8 JSON object.
    if n > TEXTURE_RENDER_THRESHOLD {
        let meta = if winner_name == "rcube" && runs.len() == 1 {
            String::new()
        } else {
            serde_json::json!({
                "winner": winner_name,
                "elapsedMs": elapsed_ms,
                "lanes": lanes_json
            })
            .to_string()
        };
        let mut bytes = Vec::with_capacity(9 + packed_moves.len() * 4 + meta.len());
        bytes.push(1u8);
        bytes.extend_from_slice(&(move_count as u32).to_le_bytes());
        bytes.extend_from_slice(&(packed_moves.len() as u32).to_le_bytes());
        for packed in &packed_moves {
            bytes.extend_from_slice(&packed.to_le_bytes());
        }
        bytes.extend_from_slice(meta.as_bytes());
        return Ok(bytes);
    }
    let json = serde_json::json!({
        "found": true,
        "solvedByRcube": true,
        "compactMoves": false,
        "winner": winner_name,
        "moveCount": move_count,
        "elapsedMs": elapsed_ms,
        "moves": json_moves,
        "notation": notation,
        "lanes": lanes_json
    })
    .to_string();
    let mut bytes = Vec::with_capacity(json.len() + 1);
    bytes.push(0u8);
    bytes.extend_from_slice(json.as_bytes());
    Ok(bytes)
}

fn scramble_with_rcube(n: usize, seed: i32) -> Result<String, String> {
    if !(4..=MAX_NATIVE_CUBE_SIZE).contains(&n) {
        return Err("invalid cube size".to_string());
    }

    let mut raw_moves = std::ptr::null_mut();
    let mut raw_move_count = 0usize;
    let mut error = [0 as c_char; 512];
    let status = unsafe {
        rcube_scramble(
            n as u32,
            seed,
            &mut raw_moves,
            &mut raw_move_count,
            error.as_mut_ptr(),
            error.len(),
        )
    };
    if status != 0 {
        let message = unsafe { CStr::from_ptr(error.as_ptr()) }
            .to_string_lossy()
            .into_owned();
        return Err(if message.is_empty() {
            "RCube scramble failed".to_string()
        } else {
            message
        });
    }
    if raw_move_count > 0 && raw_moves.is_null() {
        return Err("RCube returned an empty scramble buffer".to_string());
    }

    let engine_moves = if raw_move_count == 0 {
        Vec::new()
    } else {
        unsafe { std::slice::from_raw_parts(raw_moves, raw_move_count) }.to_vec()
    };
    unsafe { rcube_free_moves(raw_moves) };

    let mut moves = Vec::new();
    for engine_move in engine_moves {
        let movement = rcube_move_to_core(engine_move, n)?;
        if movement.is_noop() {
            continue;
        }
        let axis = match movement.axis {
            Axis::X => 0,
            Axis::Y => 1,
            Axis::Z => 2,
        };
        let (quarter_turns, direction) = match movement.turns.rem_euclid(4) {
            1 => (1, 1),
            2 => (2, 1),
            3 => (1, -1),
            _ => (0, 1),
        };
        for _ in 0..quarter_turns {
            moves.push(serde_json::json!({
                "axis": axis,
                "layer": movement.layer_start,
                "dir": direction
            }));
        }
    }

    Ok(serde_json::json!({
        "moves": moves,
        "moveCount": raw_move_count
    })
    .to_string())
}

struct ActiveSolve {
    request_token: String,
    control: NativeReductionControl,
}

#[derive(Default)]
struct SolveState {
    active: Mutex<Option<ActiveSolve>>,
}

impl SolveState {
    fn begin(&self, request_token: String, control: NativeReductionControl) -> Result<(), String> {
        let mut active = self
            .active
            .lock()
            .map_err(|_| "native solver state is unavailable".to_string())?;
        if let Some(previous) = active.replace(ActiveSolve {
            request_token,
            control,
        }) {
            previous.control.cancel();
        }
        Ok(())
    }

    /// Clear only the request that actually completed. A stale task must never
    /// remove a newer request's cancellation handle after a page reload/remount.
    fn finish(&self, request_token: &str) -> Result<(), String> {
        let mut active = self
            .active
            .lock()
            .map_err(|_| "native solver state is unavailable".to_string())?;
        if active
            .as_ref()
            .is_some_and(|solve| solve.request_token == request_token)
        {
            active.take();
        }
        Ok(())
    }

    fn cancel(&self, request_token: &str) -> Result<bool, String> {
        let mut active = self
            .active
            .lock()
            .map_err(|_| "native solver state is unavailable".to_string())?;
        if active
            .as_ref()
            .is_some_and(|solve| solve.request_token == request_token)
        {
            if let Some(solve) = active.take() {
                solve.control.cancel();
                return Ok(true);
            }
        }
        Ok(false)
    }
}

/// Run RCube on a native blocking thread. Only visible sticker colours cross the
/// frontend boundary; scramble history never reaches the solver.
#[tauri::command(rename_all = "camelCase")]
async fn solve_stickers(
    on_progress: Channel<serde_json::Value>,
    state: State<'_, SolveState>,
    request_token: String,
    n: usize,
    colors: Vec<u8>,
    solver: Option<String>,
    gullicube_fast: Option<bool>,
) -> Result<tauri::ipc::Response, String> {
    let solver = Solver::parse(solver.as_deref().unwrap_or("rcube"))?;
    if solver != Solver::Rcube && !gullicube::is_available() {
        return Err(gullicube::MISSING_MESSAGE.to_string());
    }
    if request_token.len() < 16 || request_token.len() > 128 {
        return Err("invalid solve request token".to_string());
    }
    if !(4..=MAX_NATIVE_CUBE_SIZE).contains(&n) || colors.len() != 6 * n * n {
        return Err("invalid cube size or sticker buffer".to_string());
    }

    let control = cube_wasm::native_reduction_control(n);
    state.begin(request_token.clone(), control.clone())?;

    let worker_control = control.clone();
    let join_result = tauri::async_runtime::spawn_blocking(move || {
        solve_native(
            n,
            &colors,
            &worker_control,
            solver,
            Some(std::sync::Arc::new(move |progress_info| {
                let mut payload = serde_json::json!({ "percent": progress_info.percent });
                if let Some(r) = progress_info.rcube {
                    payload["rcube"] = serde_json::json!(r);
                }
                if let Some(g) = progress_info.gullicube {
                    payload["gullicube"] = serde_json::json!(g);
                }
                if let Some(stopped) = progress_info.stopped {
                    payload["stopped"] = serde_json::json!({
                        "id": stopped.id,
                        "percent": stopped.percent,
                        "elapsedMs": stopped.elapsed_ms
                    });
                }
                if let Err(error) = on_progress.send(payload) {
                    eprintln!("failed to send solve progress: {error}");
                }
            })),
            gullicube_fast.unwrap_or(false),
        )
    })
    .await;

    // Cleanup is unconditional and token-aware, including task join failure.
    state.finish(&request_token)?;
    join_result
        .map_err(|error| format!("native solver task failed: {error}"))?
        .map(tauri::ipc::Response::new)
}

#[allow(clippy::too_many_arguments)]
#[tauri::command(rename_all = "camelCase")]
async fn solve_stickers_stream(
    on_progress: Channel<serde_json::Value>,
    on_moves: Channel<serde_json::Value>,
    state: State<'_, SolveState>,
    request_token: String,
    n: usize,
    colors: Vec<u8>,
    solver: Option<String>,
    gullicube_fast: Option<bool>,
) -> Result<tauri::ipc::Response, String> {
    if request_token.len() < 16 || request_token.len() > 128 {
        return Err("invalid solve request token".to_string());
    }
    if !((TEXTURE_RENDER_THRESHOLD + 1)..=MAX_NATIVE_CUBE_SIZE).contains(&n)
        || colors.len() != 6 * n * n
    {
        return Err("invalid streamed cube size or sticker buffer".to_string());
    }
    let control = cube_wasm::native_reduction_control(n);
    state.begin(request_token.clone(), control.clone())?;
    let worker_control = control.clone();
    let solver = Solver::parse(solver.as_deref().unwrap_or("rcube"))?;
    let run_gullicube_in_competition =
        matches!(solver, Solver::Competition | Solver::CompetitionFastest);
    let gullicube_fast = gullicube_fast.unwrap_or(false);
    if run_gullicube_in_competition && !gullicube::is_available() {
        return Err(gullicube::MISSING_MESSAGE.to_string());
    }
    let join_result = tauri::async_runtime::spawn_blocking(move || {
        let started = Instant::now();
        let ready_sent = AtomicBool::new(false);
        let ready_elapsed_ms = Mutex::new(None::<u128>);
        let last_stream_progress = Arc::new(Mutex::new(0.0f64));
        let gullicube_control = worker_control.child();
        let gullicube_progress_control = gullicube_control.clone();
        let gullicube_thread_control = gullicube_control.clone();
        let gullicube_colors = colors.clone();
        let gullicube_percent = Arc::new(Mutex::new(0.0f64));
        let gullicube_percent_thread = Arc::clone(&gullicube_percent);
        let gullicube_progress_channel = on_progress.clone();
        let gullicube_thread = if run_gullicube_in_competition {
            Some(std::thread::spawn(move || {
                let gullicube_progress_callback = move |percent: f64| {
                    let percent = percent.clamp(0.0, 100.0);
                    if let Ok(mut shared) = gullicube_percent_thread.lock() {
                        *shared = percent;
                    }
                    let _ = gullicube_progress_channel.send(serde_json::json!({
                        "percent": 0.0,
                        "rcube": 0.0,
                        "gullicube": percent
                    }));
                };
                run_gullicube(
                    n,
                    &gullicube_colors,
                    &gullicube_thread_control,
                    Some(&gullicube_progress_callback),
                    gullicube_fast,
                )
            }))
        } else {
            None
        };
        let progress = move |percent: f64| {
            // The replay handoff is the first 100% report. Raw center progress
            // can legitimately pass through values around 20%, so it must not
            // be used as a readiness marker.
            if percent >= 99.5
                && !ready_sent.swap(true, Ordering::Relaxed)
            {
                gullicube_progress_control.cancel();
            }
            // Repeat the ready flag on post-handoff updates. The frontend can
            // recover the handoff from any progress event if the first marker
            // races with channel setup or a webview refresh.
            let ready = ready_sent.load(Ordering::Relaxed);
            let display_percent = if ready {
                100.0
            } else {
                let monotonic = percent.clamp(0.0, 99.5);
                let mut last = last_stream_progress
                    .lock()
                    .unwrap_or_else(|error| error.into_inner());
                *last = (*last).max(monotonic);
                *last
            };
            let payload = if ready {
                let elapsed_ms = {
                    let mut stored = ready_elapsed_ms
                        .lock()
                        .unwrap_or_else(|error| error.into_inner());
                    *stored = Some((*stored).unwrap_or_else(|| started.elapsed().as_millis()));
                    (*stored).unwrap_or_default()
                };
                let gullicube_percent = if run_gullicube_in_competition {
                    gullicube_percent.lock().map(|value| *value).unwrap_or(0.0)
                } else {
                    0.0
                };
                let mut payload = serde_json::json!({
                    "percent": display_percent,
                    "rcube": 100.0,
                    "gullicube": gullicube_percent,
                    "ready": true,
                    "handoffElapsedMs": elapsed_ms
                });
                if run_gullicube_in_competition {
                    payload["stopped"] = serde_json::json!({
                        "id": "gullicube",
                        "percent": gullicube_percent.round(),
                        "elapsedMs": elapsed_ms
                    });
                }
                payload
            } else {
                serde_json::json!({
                    "percent": display_percent,
                    "rcube": display_percent,
                    "gullicube": 0.0
                })
            };
            if let Err(error) = on_progress.send(payload) {
                eprintln!("failed to send solve progress: {error}");
            }
        };
        let done_channel = on_moves.clone();
        let move_count = rcube_moves_stream(
            n,
            &colors,
            &worker_control,
            Some(&progress),
            on_moves,
        )?;
        if run_gullicube_in_competition {
            gullicube_control.cancel();
        }
        if let Some(thread) = gullicube_thread {
            let _ = thread.join();
        }
        let elapsed_ms = started.elapsed().as_millis();
        done_channel
            .send(serde_json::json!({ "done": true, "moveCount": move_count, "elapsedMs": elapsed_ms }))
            .map_err(|error| format!("failed to finish streamed solution: {error}"))?;
        let result = serde_json::json!({
            "found": true,
            "solvedByRcube": true,
            "compactMoves": true,
            "winner": "rcube",
            "moveCount": move_count,
            "elapsedMs": elapsed_ms,
            "moves": [],
            "notation": [],
            "lanes": [{"id":"rcube", "pct":100, "moveCount":move_count,
                       "label":"RCube center and edge reduction", "solved":true}]
        })
        .to_string();
        let mut bytes = Vec::with_capacity(result.len() + 1);
        bytes.push(0);
        bytes.extend_from_slice(result.as_bytes());
        Ok::<_, String>(bytes)
    })
    .await;
    state.finish(&request_token)?;
    join_result
        .map_err(|error| format!("native solver task failed: {error}"))?
        .map(tauri::ipc::Response::new)
}

#[tauri::command(rename_all = "camelCase")]
async fn scramble_rcube(n: usize, seed: i32) -> Result<String, String> {
    if !(4..=MAX_NATIVE_CUBE_SIZE).contains(&n) {
        return Err("invalid cube size".to_string());
    }
    tauri::async_runtime::spawn_blocking(move || scramble_with_rcube(n, seed))
        .await
        .map_err(|error| format!("native scramble task failed: {error}"))?
}

/// Which optional engines are installed, so the UI only offers working choices.
#[tauri::command]
fn available_solvers() -> serde_json::Value {
    serde_json::json!({ "rcube": true, "gullicube": gullicube::is_available() })
}

#[tauri::command(rename_all = "camelCase")]
fn cancel_solve(state: State<'_, SolveState>, request_token: String) -> Result<bool, String> {
    state.cancel(&request_token)
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .manage(SolveState::default())
        .invoke_handler(tauri::generate_handler![
            solve_stickers,
            solve_stickers_stream,
            scramble_rcube,
            available_solvers,
            cancel_solve
        ])
        .run(tauri::generate_context!())
        .expect("error while running Solvaus-hybridi");
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rcube_texture_fixture(n: usize) -> Vec<u8> {
        let mut source = cube_wasm::CubeLab::new(n);
        for (axis, start, dir) in [
            (0, 0, 1),
            (1, n / 2, -1),
            (2, 0, 1),
            (0, n / 2, -1),
            (1, 0, 1),
            (2, n / 2, -1),
        ] {
            for layer in start..start + n / 2 {
                source.apply_design_move(axis, layer, dir);
            }
        }
        source.face_colors(n)
    }

    fn replay_json_solution(n: usize, colors: &[u8], result: &[u8]) -> serde_json::Value {
        assert_eq!(result[0], 0);
        let result: serde_json::Value = serde_json::from_slice(&result[1..]).unwrap();
        let mut lab = cube_wasm::CubeLab::new(n);
        assert!(lab.load_face_colors(colors));
        for movement in result["moves"].as_array().unwrap() {
            lab.apply_design_move(
                movement["axis"].as_u64().unwrap() as u8,
                movement["layer"].as_u64().unwrap() as usize,
                movement["dir"].as_i64().unwrap() as i32,
            );
        }
        assert!(lab.is_solved(), "returned solution did not solve n={n}");
        result
    }

    #[test]
    fn gullicube_solutions_replay_and_competition_picks_shorter() {
        if !gullicube::is_available() {
            eprintln!("skipping: gullicube executable not found");
            return;
        }
        for n in [4, 5, 6] {
            let mut lab = cube_wasm::CubeLab::new(n);
            assert!(lab.scramble(40, 0x5eed + n as u64) > 0);
            let colors = lab.face_colors(n);

            let control = cube_wasm::native_reduction_control(n);
            let result =
                solve_native(n, &colors, &control, Solver::Gullicube, None, false).unwrap();
            let result = replay_json_solution(n, &colors, &result);
            assert_eq!(result["winner"], "gullicube");

            let control = cube_wasm::native_reduction_control(n);
            let both =
                solve_native(n, &colors, &control, Solver::Competition, None, false).unwrap();
            let both = replay_json_solution(n, &colors, &both);
            assert_eq!(both["lanes"].as_array().unwrap().len(), 2);
            let counts: Vec<u64> = both["lanes"]
                .as_array()
                .unwrap()
                .iter()
                .map(|lane| lane["moveCount"].as_u64().unwrap())
                .collect();
            assert_eq!(
                both["moveCount"].as_u64().unwrap(),
                *counts.iter().min().unwrap()
            );
        }
    }

    #[test]
    fn gullicube_move_parsing_matches_core_notation() {
        let size = CubeSize::new(5).unwrap();
        for (token, expected) in [
            ("U", Move::face(cube_core::Face::Up, size, -1)),
            ("R2", Move::face(cube_core::Face::Right, size, 2)),
            ("D'", Move::face(cube_core::Face::Down, size, 1)),
            ("L", Move::face(cube_core::Face::Left, size, -1)),
            ("2F'", Move::new(Axis::Z, 3, 3, 1)),
            ("3B", Move::new(Axis::Z, 2, 2, 1)),
        ] {
            assert_eq!(gullicube::parse_move(token, 5), Some(expected), "{token}");
        }
        assert_eq!(gullicube::parse_move("6U", 5), None);
        assert_eq!(gullicube::parse_move("U3", 5), None);
    }

    #[test]
    fn rcube_solution_returns_path_and_monotonic_progress() {
        let n = 4;
        let mut lab = cube_wasm::CubeLab::new(n);
        assert!(lab.scramble(18, 0x5eed) > 0);
        let colors = lab.face_colors(n);
        let control = cube_wasm::native_reduction_control(n);
        let progress = std::sync::Arc::new(Mutex::new(Vec::new()));
        let progress_callback = std::sync::Arc::clone(&progress);
        let result = solve_with_rcube(
            n,
            &colors,
            &control,
            Some(Box::new(move |percent| {
                progress_callback.lock().unwrap().push(percent);
            })),
        )
        .unwrap();
        let result = replay_json_solution(n, &colors, &result);

        assert_eq!(result["winner"], "rcube");
        assert_eq!(result["found"], true);
        let progress = progress.lock().unwrap();
        assert!(
            progress.len() > 1,
            "RCube progress callback did not stream updates"
        );
        assert_eq!(progress.last(), Some(&100.0));
        assert!(progress.windows(2).all(|pair| pair[0] <= pair[1]));
        assert!(progress[..progress.len() - 1]
            .iter()
            .all(|percent| *percent <= 99.0));
        drop(progress);
        assert_eq!(
            result["moveCount"].as_u64().unwrap() as usize,
            result["notation"].as_array().unwrap().len()
        );
    }

    #[test]
    fn rcube_texture_solution_replays_compact_move_list() {
        let n = TEXTURE_RENDER_THRESHOLD + 1;
        let colors = rcube_texture_fixture(n);
        let control = cube_wasm::native_reduction_control(n);
        let result = solve_native(n, &colors, &control, Solver::Rcube, None, false).unwrap();
        assert_eq!(result[0], 1);
        let move_count = u32::from_le_bytes(result[1..5].try_into().unwrap());
        let packed_count = u32::from_le_bytes(result[5..9].try_into().unwrap()) as usize;
        assert!(move_count > 0);
        assert!(packed_count > 0);
        assert_eq!(result.len(), 9 + packed_count * 4);

        let mut replay = cube_wasm::CubeLab::new(n);
        assert!(replay.load_face_colors(&colors));
        #[allow(unknown_lints, clippy::chunks_exact_to_as_chunks)]
        for chunk in result[9..].chunks_exact(4) {
            let packed = u32::from_le_bytes(chunk.try_into().unwrap());
            let layer = (packed & 0xFFFF) as usize;
            let axis = ((packed >> 16) & 3) as u8;
            let turns = ((packed >> 18) & 7) as i32 - 2;
            let (count, dir) = match turns.rem_euclid(4) {
                1 => (1, 1),
                2 => (2, 1),
                3 => (1, -1),
                _ => (0, 1),
            };
            for _ in 0..count {
                replay.apply_design_move(axis, layer, dir);
            }
        }
        assert!(replay.is_solved());
    }

    #[test]
    fn rcube_fast_center_replay_honors_cancellation() {
        let n = TEXTURE_RENDER_THRESHOLD + 1;
        let colors = rcube_texture_fixture(n);
        let control = cube_wasm::native_reduction_control(n);
        let progress_control = control.clone();
        let cancellation_observed = std::sync::Arc::new(AtomicBool::new(false));
        let progress_observed = std::sync::Arc::clone(&cancellation_observed);
        let progress = move |percent: f64| {
            if (76.0..=80.0).contains(&percent) {
                progress_observed.store(true, Ordering::Relaxed);
                progress_control.cancel();
            }
        };

        let run = run_rcube(n, &colors, &control, Some(&progress));
        assert!(
            cancellation_observed.load(Ordering::Relaxed),
            "RCube never reported deferred center replay progress"
        );
        assert!(
            matches!(&run.moves, Err(error) if error.contains("cancelled")),
            "RCube did not stop after cancellation during deferred center replay"
        );
    }

    #[test]
    fn rcube_scramble_replays_and_is_seeded() {
        assert!(scramble_with_rcube(MAX_NATIVE_CUBE_SIZE + 1, 0x5eed).is_err());
        let first = scramble_with_rcube(4, 0x5eed).unwrap();
        let second = scramble_with_rcube(4, 0x5eed).unwrap();
        let first: serde_json::Value = serde_json::from_str(&first).unwrap();
        let second: serde_json::Value = serde_json::from_str(&second).unwrap();
        assert_eq!(first, second);

        for n in [4, 11, 21, 32, 64, 101, MAX_NATIVE_CUBE_SIZE] {
            let scramble = if n == 4 {
                first.clone()
            } else {
                serde_json::from_str(&scramble_with_rcube(n, 0x5eed).unwrap()).unwrap()
            };
            let moves = scramble["moves"].as_array().unwrap();
            assert_eq!(scramble["moveCount"].as_u64().unwrap() as usize, 27 * n);
            if n == MAX_NATIVE_CUBE_SIZE {
                for movement in moves {
                    assert!(movement["layer"].as_u64().unwrap() < n as u64);
                    assert!([-1, 1].contains(&movement["dir"].as_i64().unwrap()));
                }
                continue;
            }

            let mut lab = cube_wasm::CubeLab::new(n);
            for movement in moves {
                lab.apply_design_move(
                    movement["axis"].as_u64().unwrap() as u8,
                    movement["layer"].as_u64().unwrap() as usize,
                    movement["dir"].as_i64().unwrap() as i32,
                );
            }
            assert!(!lab.is_solved());
            let colors = lab.face_colors(n);
            assert_eq!(colors.len(), 6 * n * n);
            assert!(lab.load_face_colors(&colors));
            if n != 4 {
                continue;
            }

            let control = cube_wasm::native_reduction_control(n);
            let solution = solve_with_rcube(n, &colors, &control, None).unwrap();
            let solution: serde_json::Value = serde_json::from_slice(&solution[1..]).unwrap();
            for movement in solution["moves"].as_array().unwrap() {
                lab.apply_design_move(
                    movement["axis"].as_u64().unwrap() as u8,
                    movement["layer"].as_u64().unwrap() as usize,
                    movement["dir"].as_i64().unwrap() as i32,
                );
            }
            assert!(lab.is_solved());
        }
    }

    #[test]
    #[ignore = "release-mode RCube size-scaling and replay gate"]
    fn rcube_large_cube_wide_turn_states() {
        for n in [11, 21, 32, 51, 64, 101, MAX_NATIVE_CUBE_SIZE] {
            let width = n / 2;
            let mut source = cube_wasm::CubeLab::new(n);
            for (axis, start, dir) in [
                (0, 0, 1),
                (1, n - width, -1),
                (2, 0, 1),
                (0, n - width, -1),
                (1, 0, 1),
                (2, n - width, -1),
            ] {
                for layer in start..start + width {
                    source.apply_design_move(axis, layer, dir);
                }
            }
            let colors = source.face_colors(n);
            let control = NativeReductionControl::with_timeout(std::time::Duration::from_secs(30));
            let started = Instant::now();
            let result = solve_with_rcube(n, &colors, &control, None);
            eprintln!(
                "RCube N={n} browser-smoke state elapsed: {:?}",
                started.elapsed()
            );
            let result = result.expect("RCube must solve and replay the browser-smoke state");
            assert!(result.len() > 9 || result[0] == 0);
            if result[0] == 0 {
                let result: serde_json::Value = serde_json::from_slice(&result[1..]).unwrap();
                assert_eq!(result["winner"], "rcube");
            }
        }
    }

    #[test]
    fn rcube_solution_replays_at_101() {
        let n = 101;
        let width = n / 2;
        let mut lab = cube_wasm::CubeLab::new(n);
        for (axis, start, dir) in [
            (0, 0, 1),
            (1, n - width, -1),
            (2, 0, 1),
            (0, n - width, -1),
            (1, 0, 1),
            (2, n - width, -1),
        ] {
            for layer in start..start + width {
                lab.apply_design_move(axis, layer, dir);
            }
        }
        let colors = lab.face_colors(n);
        let control = NativeReductionControl::with_timeout(std::time::Duration::from_secs(30));
        let result = solve_with_rcube(n, &colors, &control, None).unwrap();
        assert_eq!(result[0], 1, "expected packed native move result");

        let packed_count = u32::from_le_bytes(result[5..9].try_into().unwrap()) as usize;
        assert!(
            packed_count > 0,
            "RCube should return its actual solution path"
        );
        let (packed_moves, remainder) = result[9..9 + packed_count * 4].as_chunks::<4>();
        assert!(remainder.is_empty());
        for packed in packed_moves {
            let value = u32::from_le_bytes(*packed);
            let axis = ((value >> 16) & 3) as u8;
            let layer = (value & 0xFFFF) as usize;
            let turns = ((value >> 18) & 7) as i32 - 2;
            let amount = turns.rem_euclid(4);
            let dir = if amount == 3 { -1 } else { 1 };
            for _ in 0..if amount == 2 {
                2
            } else if amount == 0 {
                0
            } else {
                1
            } {
                lab.apply_design_move(axis, layer, dir);
            }
        }
        assert!(
            lab.is_solved(),
            "RCube's returned solution path did not solve the 101x101 state"
        );
    }

    #[test]
    fn stale_completion_cannot_clear_or_cancel_new_request() {
        let state = SolveState::default();
        let old = cube_wasm::native_reduction_control(4);
        let new = cube_wasm::native_reduction_control(4);
        state
            .begin("old-request-token-0001".to_string(), old.clone())
            .unwrap();
        state
            .begin("new-request-token-0002".to_string(), new.clone())
            .unwrap();
        assert!(!old.should_continue(), "replacement must cancel old work");

        state.finish("old-request-token-0001").unwrap();
        assert!(
            new.should_continue(),
            "stale completion cleared new control"
        );
        assert!(!state.cancel("old-request-token-0001").unwrap());
        assert!(state.cancel("new-request-token-0002").unwrap());
        assert!(!new.should_continue());
    }
}
