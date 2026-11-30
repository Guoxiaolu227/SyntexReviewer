"""Offline revalidation of recorded final model responses. Never sends an API call."""
import json
from pathlib import Path
from .common import append_jsonl, digest, fingerprint, jsonl, load_json, now
from .provider import API


class ReplayAPI:
    mode = "offline_replay"

    def __init__(self, source_run, destination, cfg):
        self.source = Path(source_run).resolve()
        self.destination = Path(destination).resolve()
        manifest = load_json(self.source / "run.json")
        if manifest["config"] != cfg or manifest["status"] != "completed" or manifest.get("execution_mode", "live") != "live":
            raise ValueError("Offline replay requires a complete source run with identical API configuration")
        audit_path = self.source / "audit.jsonl"
        if digest(audit_path.read_bytes()) != manifest["audit_sha256"]:
            raise ValueError("Source audit changed")
        self.provenance = {"source_run": str(self.source), "source_run_fingerprint": manifest["run_fingerprint"],
            "source_prepared_fingerprint": manifest["prepared_fingerprint"], "source_sha256": manifest["source_sha256"],
            "source_audit_sha256": digest(audit_path.read_bytes()),
            "source_ledger_sha256": digest((self.source / "requests.jsonl").read_bytes()),
            "source_selected_ids": manifest["selected_ids"], "new_paid_calls": 0}
        price_snapshot = self.source / "pricing_snapshot.json"
        self.provenance["price_snapshot_sha256"] = digest(price_snapshot.read_bytes()) if price_snapshot.exists() else None
        self.sentence_id = None
        self.replies = {}
        for row in jsonl(audit_path):
            for role in ("splitter", "verifier"):
                field = role + "_response"
                if field not in row:
                    continue
                prompt = (self.source / f"{role}_prompt.txt").read_text(encoding="utf-8")
                if digest(prompt) != manifest["prompt_hashes"][role]:
                    raise ValueError("Source prompt snapshot changed")
                data = {"target": row["original"], "paragraph_context": row["context"]} if role == "splitter" else {
                    "original": row["original"], "proposed_sentences": row["proposal"]["sentences"], "paragraph_context": row["context"]}
                messages = [{"role": "system", "content": prompt}, {"role": "user", "content": json.dumps(data, ensure_ascii=False)}]
                self.replies[(row["sentence_id"], role, fingerprint(messages))] = row[field]
        # Supplying a dummy client avoids reading credentials or instantiating a live client.
        self.source_accounts = API(cfg, self.source, client=object()).accounts()

    def set_sentence(self, sentence_id):
        self.sentence_id = sentence_id

    def call(self, role, messages, cache_key):
        key = self.sentence_id, role, fingerprint(messages)
        if key not in self.replies:
            raise ValueError("No exact recorded response for these messages; replay never falls back to a live call")
        append_jsonl(self.destination / "replay_events.jsonl", {"at": now(), "role": role,
            "sentence_id": self.sentence_id, "request_fingerprint": key[2], "source_run": str(self.source), "new_paid_calls": 0})
        return self.replies[key]

    def accounts(self):
        return self.source_accounts
