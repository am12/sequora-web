"""Parse and validate the sequence a visitor pastes."""

from __future__ import annotations

import re
from dataclasses import dataclass

NUCLEOTIDE = set("ACGTUNRYKMSWBDHV")
AMINO_ACID = set("ACDEFGHIKLMNPQRSTVWYBXZJUO")
MIN_LENGTH = 10


class SequenceError(ValueError):
    pass


@dataclass(frozen=True)
class ParsedSequence:
    sequence: str
    kind: str          # "dna", "rna" or "protein"
    header: str        # FASTA header without ">", or ""

    @property
    def unit(self) -> str:
        return "aa" if self.kind == "protein" else "nt"

    def describe(self) -> str:
        label = {"dna": "DNA", "rna": "RNA", "protein": "Protein"}[self.kind]
        return f"{label}, {len(self.sequence):,} {self.unit}"


def parse(text: str, max_length: int) -> ParsedSequence:
    text = (text or "").strip()
    if not text:
        raise SequenceError("Paste a DNA, RNA or protein sequence.")

    header = ""
    lines = text.splitlines()
    if lines[0].startswith(">"):
        header = lines[0][1:].strip()
        lines = lines[1:]
    if any(line.startswith(">") for line in lines):
        raise SequenceError("Paste one sequence at a time.")

    # Tolerate GenBank-style numbering, spaces and a terminal stop codon.
    body = re.sub(r"[\s\d]", "", "".join(lines)).upper().rstrip("*")
    bad = sorted(set(body) - AMINO_ACID - NUCLEOTIDE)
    if bad:
        shown = " ".join(repr(c) for c in bad[:5])
        raise SequenceError(f"The sequence contains characters that are not residues: {shown}.")
    if len(body) < MIN_LENGTH:
        raise SequenceError(f"The sequence needs at least {MIN_LENGTH} residues.")
    if len(body) > max_length:
        raise SequenceError(f"The demo accepts sequences up to {max_length:,} residues; this one has {len(body):,}.")

    return ParsedSequence(sequence=body, kind=_kind(body), header=header[:200])


def _kind(seq: str) -> str:
    if set(seq) <= NUCLEOTIDE:
        acgtu = sum(seq.count(c) for c in "ACGTU")
        if acgtu >= 0.9 * len(seq):
            return "rna" if "U" in seq and "T" not in seq else "dna"
    return "protein"


def title_for(parsed: ParsedSequence, question: str) -> str:
    if parsed.header:
        return parsed.header[:90]
    q = " ".join(question.split())
    if q:
        return q if len(q) <= 90 else q[:87].rstrip() + "…"
    return parsed.describe()
