.PHONY: build test eval check
build:
	cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
	cmake --build build

test: build
	cd build && ctest --output-on-failure

.PHONY: test-portable
test-portable:
	mkdir -p build
	$(CXX) -std=c++17 -Wall -Wextra -Wpedantic -Icore core/search.cpp tests/search_test.cpp -o build/search-portable
	build/search-portable tests/dict
	PYTHONPATH=tests python3 -m unittest test_adaptive test_composition test_context test_correction test_page test_personal test_sequences test_eval.Scoring

eval: build
	python3 -m eval.run

check: test
	python3 -m eval.run --check-reference

.PHONY: phase2
phase2: test
	python3 -m eval.phase2

.PHONY: ranker model phase3
ranker:
	RUSTFLAGS="-C target-cpu=native" cargo build --manifest-path ranker/Cargo.toml --release --locked --target-dir build/ranker

model:
	python3 -m eval.models

phase3: ranker model test
	python3 -m eval.phase3

.PHONY: train-env train-data train-fit train-compare
train-env:
	test -x .venv/bin/python || uv venv --python 3.12 .venv
	uv pip install --python .venv/bin/python -r train/requirements.txt --index https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match

train-data: build model
	python3 -m train.data

train-fit: ranker train-env train-data
	.venv/bin/python -m unittest train.test_network -v
	.venv/bin/python -m train.fit

train-compare: train-fit
	.venv/bin/python -m train.compare

.PHONY: train-damped
train-damped: train-compare
	.venv/bin/python -m train.conservative
	.venv/bin/python -m train.compare --damped

.PHONY: dialogue-data dialogue-fit dialogue-compare
dialogue-data: build
	python3 -m train.dialogue.data

dialogue-fit: ranker model train-env dialogue-data
	.venv/bin/python -m unittest train.test_network -v
	.venv/bin/python -m train.dialogue.fit

dialogue-compare: dialogue-fit
	python3 -m train.dialogue.compare

.PHONY: context-build
context-build:
	cmake -S . -B build/context -DAI_IME_CONTEXT=ON -DCMAKE_BUILD_TYPE=Release
	cmake --build build/context --target aiimecontext

.PHONY: phase4 context-probe
phase4: test ranker model
	python3 -m eval.phase4

context-probe: context-build build ranker model
	python3 -m context.probe

.PHONY: desktop-build desktop-test
desktop-build: build context-build ranker model
	cmake --build build/context --target aiime
	python3 -m frontend.lexicon
	cp build/ranker/release/ime-ranker models/reranker-4M.safetensors build/context/

desktop-test: desktop-build
	python3 -m frontend.test_apps
	python3 -m frontend.test_features
	python3 -m frontend.test_contexts
	python3 -m frontend.test_native
	python3 -m frontend.test_correction
	python3 -m frontend.test_retype
	python3 -m frontend.test_composition
	python3 -m frontend.test_sequences
	python3 -m frontend.test_install
	python3 -m frontend.test_adaptive

.PHONY: desktop-compat
desktop-compat: desktop-test
	python3 -m frontend.test_selection
	python3 -m frontend.test_browser
	python3 -m frontend.test_terminal
	python3 -m frontend.test_wayland
	python3 -m frontend.test_browser --wayland

.PHONY: install rollback uninstall desktop-bench release
install: desktop-build
	python3 -m frontend.install
rollback:
	python3 -m frontend.install rollback
uninstall:
	python3 -m frontend.install uninstall
desktop-bench: desktop-build
	python3 -m frontend.benchmark
	python3 -m frontend.benchmark --typos
release:
	python3 -m tools.release

.PHONY: desktop-eval desktop-sentences desktop-sequences desktop-stress
desktop-eval: desktop-build
	python3 -m frontend.evaluate

desktop-sentences: desktop-build
	python3 -m frontend.evaluate_composition

desktop-sequences: desktop-build
	python3 -m frontend.evaluate_composition --sequences

desktop-stress: desktop-build
	python3 -m frontend.evaluate_composition --stress

.PHONY: desktop-typos
desktop-typos: desktop-build train-data
	python3 -m frontend.evaluate_typos
	python3 -m frontend.evaluate_typos --plain

.PHONY: adaptive-enable
IDLE_XML = $(shell pkg-config --variable=pkgdatadir wayland-protocols)/staging/ext-idle-notify/ext-idle-notify-v1.xml
build/idle-watch: train/idle.c
	mkdir -p build
	wayland-scanner client-header $(IDLE_XML) build/idle-client.h
	wayland-scanner private-code $(IDLE_XML) build/idle-protocol.c
	$(CC) -Wall -O2 -Ibuild train/idle.c build/idle-protocol.c $$(pkg-config --cflags --libs wayland-client) -o $@

adaptive-enable: build/idle-watch
	build/idle-watch --probe
	.venv/bin/python -I -c 'import torch, numpy, safetensors'
	python3 -m train.setup
