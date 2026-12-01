"""Route one turn with the one-model router (train_fused.py output). No LLM.

Spreadsheets (.csv, .tsv, .xlsx, .xls, .xlsm) always go to the sandbox: if any attached file is one, the
model is not called. Every other turn (pdf, docx, pptx, txt, images) is routed by the model.

    python predict_fused.py --model models/v6/router --question "How many tables are in this report?" --files a.pdf

    from predict_fused import FusedRouter
    r = FusedRouter("models/v6/router")
    r.route("How many tables are in this report?", ["a.pdf"])  # -> {"route": "sandbox", "p_sandbox": 0.93, "threshold": 0.3333}
    r.route("What is the total?", ["a.xlsx"])                  # -> {"route": "sandbox", "p_sandbox": None, "rule": "spreadsheet"}
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import torch

ROUTER = Path(__file__).resolve().parent
sys.path.insert(0, str(ROUTER))
sys.path.insert(0, str(ROUTER.parent))
from doc_features import features_from_path  # noqa: E402
from featurize import feature_row, text_input  # noqa: E402
from train_fused import Router, Scaler  # noqa: E402

SPREADSHEET = {".csv", ".tsv", ".xlsx", ".xls", ".xlsm", ".xlsb", ".ods", ".numbers"}  # spreadsheets always go to the sandbox


class FusedRouter:
    def __init__(self, path, device: str = "cpu"):
        from transformers import AutoTokenizer
        path = Path(path)
        self.cfg = json.loads((path / "router.json").read_text(encoding="utf-8"))
        self.scaler = Scaler.from_json(self.cfg["scaler"])
        self.tok = AutoTokenizer.from_pretrained(str(path / "encoder"))
        self.net = Router(2 * len(self.scaler.cols), len(self.cfg["categories"]), self.cfg["use_feats"], base=str(path / "encoder"))
        self.net.load_state_dict(torch.load(path / "heads.pt", map_location="cpu"), strict=False)
        self.net.to(device).eval()
        self.device, self.threshold = device, float(self.cfg["threshold"])

    @torch.no_grad()
    def p_sandbox(self, question: str, files: list) -> float:
        """files: doc_features dicts (one per attached file)."""
        row = {f"f_{k}": v for k, v in feature_row(files, level=2).items()}
        text = self.cfg.get("text_prefix", "") + text_input(question, files)   # "query: " for E5 encoders, else ""
        if self.cfg.get("variant") == "text_feats":   # design C: the file statistics as words in front of the question
            from train_fused import feat_text, prefix
            t0 = text_input(question, files)
            text = self.cfg.get("text_prefix", "") + prefix(t0) + "(" + feat_text(row) + ") " + t0[len(prefix(t0)):]
        t = self.tok([text], truncation=True, max_length=self.cfg["max_len"], return_tensors="pt")
        x = torch.from_numpy(self.scaler.transform([row])).to(self.device)
        logit = self.net(t["input_ids"].to(self.device), t["attention_mask"].to(self.device), x)[0]
        return float(torch.sigmoid(logit)[0])

    def route(self, question: str, paths: list) -> dict:
        if any(Path(str(x)).suffix.lower() in SPREADSHEET for x in paths):
            return {"route": "sandbox", "p_sandbox": None, "rule": "spreadsheet"}
        p = self.p_sandbox(question, [features_from_path(str(x)) for x in paths])
        return {"route": "sandbox" if p > self.threshold else "direct", "p_sandbox": round(p, 4), "threshold": self.threshold}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", type=Path, default=ROUTER / "models/combined_v5/router")
    ap.add_argument("--question", required=True)
    ap.add_argument("--files", nargs="*", default=[])
    a = ap.parse_args()
    print(json.dumps(FusedRouter(a.model).route(a.question, a.files)))


if __name__ == "__main__":
    main()
