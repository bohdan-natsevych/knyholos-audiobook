"""Builds tinyasr.wasm: python build.py. Needs git, and Rust from rustup with the target wasm32-unknown-unknown."""
import pathlib
import re
import shutil
import subprocess
import tempfile

SOURCE = "https://github.com/dkaraush/tinyasr"
COMMIT = "c2e03f26442ab2e4b9e14c3919a85eede2f86d84"
HERE = pathlib.Path(__file__).resolve().parent


def run(*command, cwd):
    subprocess.run(command, cwd=cwd, check=True)


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        crate = pathlib.Path(folder, "crate")
        source = crate / "tinyasr"
        shutil.copytree(HERE / "src", crate / "src")
        shutil.copy(HERE / "Cargo.toml", crate)
        source.mkdir()
        run("git", "init", "--quiet", cwd=source)
        run("git", "fetch", "--quiet", "--depth", "1", SOURCE, COMMIT, cwd=source)
        run("git", "checkout", "--quiet", "FETCH_HEAD", cwd=source)
        # src/lib.rs decodes with these two modules, which TinyASR keeps to itself.
        library = source / "src" / "lib.rs"
        text, opened = re.subn(r"^mod (model|text);$", r"pub mod \1;", library.read_text(encoding="utf-8"), flags=re.M)
        if opened != 2:
            raise SystemExit(f"{library.name} of TinyASR has {opened} of the 2 modules to make public.")
        library.write_text(text, encoding="utf-8", newline="\n")
        # Plain SIMD128: relaxed SIMD may round differently from one CPU to the next, and so hear other words.
        run("cargo", "build", "--release", "--target", "wasm32-unknown-unknown", "--target-dir", str(crate / "target"),
            "--config", 'build.rustflags=["-Ctarget-feature=+simd128"]', cwd=crate)
        shutil.copy(crate / "target/wasm32-unknown-unknown/release/tinyasr_clip.wasm", HERE / "tinyasr.wasm")
    print(f"Built {HERE / 'tinyasr.wasm'}")


if __name__ == "__main__":
    main()
