# Copy of Formula/rxr.rb in the iTofu/homebrew-tap tap; keep the two the same. For a new tag,
# update url and sha256:
#   curl -fsSL https://github.com/iTofu/rxr/archive/refs/tags/vX.Y.Z.tar.gz | shasum -a 256
class Rxr < Formula
  desc "Resume the agent sessions of Rex terminal panes after a Rex Server restart"
  homepage "https://github.com/iTofu/rxr"
  url "https://github.com/iTofu/rxr/archive/refs/tags/v0.3.2.tar.gz"
  sha256 "c904b9d3e17cbec8c1b355c1e3b65eeae88ca3d312acbd867721818e9b64e8ef"
  license "MIT"

  depends_on "rust" => :build

  deny_network_access!

  def fetch
    system "cargo", "fetch", *std_cargo_fetch_args
  end

  def install
    system "cargo", "install", *std_cargo_args(root: buildpath/"stage")
    # Render the hooks for the stable opt path, even while building in the keg.
    system buildpath/"stage/bin/rxr-core", "install", "build", libexec, opt_libexec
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
