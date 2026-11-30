from __future__ import annotations

import importlib.metadata
import re
import time
from pathlib import Path
from .common import digest

PROCESSORS = {"tokenize": "ewt", "mwt": "ewt", "pos": "ewt_nocharlm",
              "lemma": "ewt_nocharlm", "depparse": "ewt_nocharlm"}
CLAUSE_DEPS = {"advcl", "acl:relcl", "ccomp", "xcomp", "parataxis"}
CONNECTIVES = re.compile(r"\b(?:although|though|whereas|while|because|unless|provided that|even if|which|whose|whether)\b", re.I)


class Parser:
    def __init__(self, resources_dir):
        import stanza
        start = time.perf_counter()
        resources_dir = Path(resources_dir).resolve()
        if not (resources_dir / "resources.json").exists():
            raise ValueError("Missing Stanza resources; run download-models explicitly")
        self.pipeline = stanza.Pipeline("en", processors=PROCESSORS, package=None,
                                        dir=str(resources_dir), use_gpu=False,
                                        download_method=stanza.DownloadMethod.NONE, verbose=False)
        self.info = {"stanza_version": importlib.metadata.version("stanza"), "processors": PROCESSORS,
                     "resolved_model_paths": {name: processor.config.get("model_path") for name, processor in self.pipeline.processors.items()},
                     "device": "cpu", "resources_dir": str(resources_dir),
                     "resources_sha256": digest((resources_dir / "resources.json").read_bytes()),
                     "weights": {str(p.relative_to(resources_dir)): digest(p.read_bytes())
                                 for p in sorted((resources_dir / "en").rglob("*.pt"))},
                     "initialization_seconds": time.perf_counter() - start}

    def __call__(self, text):
        document = self.pipeline(text)
        result = []
        for sentence in document.sentences:
            words = []
            for token in sentence.tokens:
                for word in token.words:
                    words.append({"id": word.id, "text": word.text, "lemma": word.lemma,
                                  "upos": word.upos, "xpos": word.xpos, "feats": word.feats,
                                  "head": word.head, "deprel": word.deprel,
                                  "start": getattr(word, "start_char", None) if getattr(word, "start_char", None) is not None else token.start_char,
                                  "end": getattr(word, "end_char", None) if getattr(word, "end_char", None) is not None else token.end_char})
            result.append({"start": sentence.tokens[0].start_char, "end": sentence.tokens[-1].end_char,
                           "words": words})
        return result


def syntax(words, text, cfg):
    reasons = []
    predicates = []
    for word in words:
        dep = word["deprel"]
        if dep in CLAUSE_DEPS or dep.split(":")[0] == "advcl":
            reasons.append(f"dependency:{dep}")
            predicates.append(word["id"])
        if dep == "conj" and (word["upos"] in {"VERB", "AUX"} or any(
                w["head"] == word["id"] and w["deprel"].split(":")[0] in {"cop", "nsubj", "csubj"} for w in words)):
            reasons.append("predicate_conjunction")
            predicates.append(word["id"])
    if ";" in text:
        reasons.append("semicolon")
    if CONNECTIVES.search(text):
        reasons.append("clausal_connective")
    count = sum(w["upos"] not in {"PUNCT", "SYM"} for w in words)
    if count >= cfg["long_sentence_words"]:
        reasons.append("length_recall_heuristic")
    heads = {w["id"]: w["head"] for w in words}
    depths = []
    for word in words:
        node, visited, depth = word["id"], set(), 0
        while node:
            if node in visited or node not in heads:
                raise ValueError("Invalid dependency tree")
            visited.add(node)
            depth += 1
            node = heads[node]
        depths.append(depth)
    return {"word_count": count, "dependency_depth": max(depths, default=0),
            "clause_count_approx": 1 + len(set(predicates)), "candidate_reasons": sorted(set(reasons))}
