# OpenCode integration

`colabctl` ships with an always-on OpenCode policy and a discoverable skill so
every chat knows to route GPU work to Colab.

## Install

```sh
# 1) Skill (auto-discovered)
mkdir -p ~/.config/opencode/skills/colab-gpu
cp integrations/opencode/SKILL.md ~/.config/opencode/skills/colab-gpu/SKILL.md

# 2) Edit the paths inside SKILL.md to point at your colabctl directory
#    (replace the default /path/to/colabctl).
```

Then append the block in `policy.md` to `~/.config/opencode/AGENTS.md` (or
merge it) so the policy is injected into every session.

After that, asking any OpenCode session for training, CUDA, or inference will
route to Colab automatically.
