CORE := target/release/rxr-core

.PHONY: build test check install uninstall dry-run clean

build:
	cargo build --release --locked

test: check
	cargo test --release --locked

check: build
	zsh -n src/rxr.zsh

install: build
	$(CORE) install

uninstall: build
	$(CORE) install uninstall

dry-run: build
	$(CORE) install --dry-run

clean:
	cargo clean
