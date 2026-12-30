//! The WebAssembly module that app/tinyasr.py runs: TinyASR hears a piece of audio as a whole, without the cutting at
//! pauses that its own API always does. It imports nothing. The caller writes into memory from `reserve`; `load` and
//! `hear` return the length of a UTF-8 text that lies at `text()` until the next call.

use std::alloc::{Layout, alloc, dealloc};
use std::sync::{Mutex, OnceLock};
use tinyasr::model::Model;

static MODEL: OnceLock<Model> = OnceLock::new();
static TEXT: Mutex<String> = Mutex::new(String::new());

fn layout(bytes: usize) -> Layout {
    Layout::from_size_align(bytes.max(1), 16).unwrap()
}

fn answer(text: String) -> usize {
    let mut kept = TEXT.lock().unwrap();
    *kept = text;
    kept.len()
}

/// `bytes` bytes that samples can lie in, for `release`.
#[unsafe(no_mangle)]
pub extern "C" fn reserve(bytes: usize) -> *mut u8 {
    unsafe { alloc(layout(bytes)) }
}

/// # Safety
/// `at` came from `reserve(bytes)`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn release(at: *mut u8, bytes: usize) {
    unsafe { dealloc(at, layout(bytes)) }
}

/// Loads the model file (.tzf) at `at`, once. The text is why it cannot be used, empty when it can.
/// # Safety
/// `at` has `bytes` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn load(at: *const u8, bytes: usize) -> usize {
    let file = unsafe { std::slice::from_raw_parts(at, bytes) };
    let loaded = Model::from_bytes(file).and_then(|model| MODEL.set(model).map_err(|_| "a model is loaded already"));
    answer(loaded.err().unwrap_or_default().to_string())
}

/// The number of the language `code` (two ASCII letters, the first one in the low byte) in the loaded model, -1
/// without it.
#[unsafe(no_mangle)]
pub extern "C" fn language(code: u32) -> i32 {
    let code = [code as u8, (code >> 8) as u8];
    MODEL.get().unwrap().langs.iter().position(|lang| lang.code.as_bytes() == code).map_or(-1, |n| n as i32)
}

/// The text is what is said in the `samples` samples (16 kHz, one channel) at `at`, in the language of this number.
/// # Safety
/// `at` has `samples` floats.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn hear(at: *const f32, samples: usize, language: usize, beam: usize) -> usize {
    let (model, audio) = (MODEL.get().unwrap(), unsafe { std::slice::from_raw_parts(at, samples) });
    let tokens = model.full(audio, language, beam, false, None);
    let words = tinyasr::text::words(&model.pieces, &tokens, 0.0);
    answer(words.into_iter().map(|word| word.w).collect::<Vec<_>>().join(" "))
}

#[unsafe(no_mangle)]
pub extern "C" fn text() -> *const u8 {
    TEXT.lock().unwrap().as_ptr()
}
