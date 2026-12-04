# Copy of Formula/rxr.rb in the iTofu/homebrew-tap tap; keep the two the same. For a new tag,
# update url and sha256:
#   curl -fsSL https://github.com/iTofu/rxr/archive/refs/tags/vX.Y.Z.tar.gz | shasum -a 256
class Rxr < Formula
  desc "Resume the agent sessions of Rex terminal panes after a Rex Server restart"
  homepage "https://github.com/iTofu/rxr"
  url "https://github.com/iTofu/rxr/archive/refs/tags/v0.1.1.tar.gz"
  sha256 "45506c86dfdb87aeae9520a8e126cbf2f95c678250ef260a6731ba91128d3ced"
  license "MIT"

  # rxr needs Python 3.9+ and its standard library only. On macOS that is /usr/bin/python3,
  # which comes with the Command Line Tools Homebrew itself requires, at a path no upgrade moves.
  uses_from_macos "python"

  def install
    python = if OS.mac?
      "/usr/bin/python3"
    else
      formula_opt_bin("python")/"python3"
    end
    libexec.install "install.py", "src"
    # rxr-core pinned to python; the hooks and the ~/.zshrc line that `rxr setup` writes name
    # opt_libexec, which stays the same across versions, so upgrades leave them (and Codex's
    # /hooks approval) as they are
    system python, "-IB", libexec/"install.py", "build", libexec, opt_libexec, "--python", python
    # bin.write_exec_script's wrapper, by hand: that one is named after its target (rxr-core)
    (bin/"rxr").write <<~SH
      #!/bin/sh
      exec "#{opt_libexec}/rxr-core" "$@"
    SH
    chmod 0755, bin/"rxr"
  end

  def caveats
    <<~EOS
      Homebrew can't write to your home directory. To add rxr's agent hooks and its
      ~/.zshrc line, run:
        rxr setup
      then open a new shell in a Rex pane. Running it again changes nothing.

      Run `rxr setup` again after every `brew upgrade rxr`: Pi's extension and
      opencode 2.x's plugins/rxr/tui.ts are copies it renders, and it only rewrites
      them when the new version changed them.

      Before `brew uninstall rxr`, take them out again:
        rxr setup --remove
    EOS
  end

  test do
    assert_equal "rxr #{version}", shell_output("#{bin}/rxr --version").strip

    ENV["XDG_STATE_HOME"] = (testpath/".local/state").to_s
    (testpath/".claude").mkpath
    system bin/"rxr", "setup"
    settings = JSON.parse((testpath/".claude/settings.json").read)
    assert_equal "#{opt_libexec}/rxr-core hook claude start",
                 settings.dig("hooks", "SessionStart", 0, "hooks", 0, "command")
    assert_match "source #{opt_libexec}/rxr.zsh", (testpath/".zshrc").read

    system bin/"rxr", "setup", "--remove"
    refute_path_exists testpath/".claude/settings.json"
    refute_path_exists testpath/".zshrc"
  end
end
