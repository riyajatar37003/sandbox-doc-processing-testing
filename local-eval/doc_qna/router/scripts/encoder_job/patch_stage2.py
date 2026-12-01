from pathlib import Path

p = Path("/private/tmp/claude-502/-Users-riyaj-atar-Documents-offglide-my-paper/46eda273-68d0-49e2-be93-563778bef4e1/scratchpad/encoder_job/stage2/run_encoders.sh")
s = p.read_text()
start = s.index("cat > /tmp/encoders.txt <<'EOF'")
end = s.index("train_one() {")
new = (
    "cat > /tmp/encoders.txt <<'EOF'\n"
    "bekko_a8m|hotchpotch/bekko-embedding-v1-a8m|3e-5|\n"
    "bert_mini|./bert_mini_st|1e-4|\n"
    "EOF\n"
    "export TORCHDYNAMO_DISABLE=1   # ModernBERT tries torch.compile; the image has no C compiler\n\n"
)
s = s[:start] + new + s[end:]
p.write_text(s)
print("patched")
