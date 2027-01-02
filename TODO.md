# TODO

Ideas and known problems of Knyholos. Nothing here is promised or scheduled. Discuss an entry in the [issues](https://github.com/bohdan-natsevych/knyholos-audiobook/issues) before you start on it.

## Ideas

These come from open pull requests to [Alexandria](https://github.com/Finrandojin/alexandria-audiobook), the project that Knyholos is a fork of. The credit for each belongs to its author; whoever brings one over names them in the commit (`Co-authored-by`) and in the acknowledgements of the README.

1. **M4B chapters from the EPUB** - [PR #114](https://github.com/Finrandojin/alexandria-audiobook/pull/114) by [Tamriel](https://github.com/Tamriel)
   Take the chapters from the structure and the table of contents of the EPUB. Knyholos finds headings by their words: "Chapter 1" and "Epilogue" start a chapter, a title such as "The Boy Who Lived" does not.
2. **Title and author from the EPUB** - [PR #111](https://github.com/Finrandojin/alexandria-audiobook/pull/111) by [Tamriel](https://github.com/Tamriel)
   Fill in the title and the author of the M4B from the metadata of the EPUB, and use them in the names of downloaded files. Now the title starts as the name of the file, and the author empty.
3. **Choose the chapters to generate** - [PR #112](https://github.com/Finrandojin/alexandria-audiobook/pull/112) by [Tamriel](https://github.com/Tamriel)
   Make an audiobook of some chapters of an EPUB. It needs a design of its own here: the text check compares the lines with the whole book, so it has to know which chapters were chosen.
4. **Turn off hidden reasoning** - [PR #107](https://github.com/Finrandojin/alexandria-audiobook/pull/107) by [Tamriel](https://github.com/Tamriel)
   Send `reasoning_effort` for the script and the review, so that a cloud LLM spends no tokens on reasoning that nobody sees. The llama.cpp server of the local notebook already runs without it.

## Known Problems

1. **Docker loses the open project when its container is made anew.** `docker-compose.yml` mounts the folders for books, clips and saved projects, but not the files of the open project: `state.json`, `annotated_script.json`, `chunks.json` and `voice_config.json` in the data root. The whole data root should be one volume, named by `KNYHOLOS_DATA_DIR`. Until then, save a version on **Book** before you recreate the container. [PR #88](https://github.com/Finrandojin/alexandria-audiobook/pull/88) by [BenSchweikert](https://github.com/BenSchweikert) solves the same problem in Alexandria.
2. **Only Windows opens the models.** On Linux and macOS you start the servers of the models yourself and say so in **Settings**, **Models**: `app/local_models.py` has the commands of the Windows builds only. The page itself was tested in Chromium on Linux with stand-ins for the model servers.
