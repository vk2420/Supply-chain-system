"""Domain-neutral building blocks: schemas, column mapping, validation.

Nothing in this module knows about warehouses. A domain pack (labour planning
today; buying, selling or merchandising later) describes its input files as
``Schema`` objects and reuses ``apply_mapping`` and ``validate`` to turn a
messy export into a clean table with a readable report.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd


@dataclass
class Field:
    name: str
    kind: str = "text"  # text | int | float | date | datetime
    required: bool = True
    min_value: float | None = None
    allowed: list[str] | None = None
    description: str = ""
    example: str = ""


@dataclass
class Schema:
    name: str
    fields: list[Field]
    key: list[str] = field(default_factory=list)  # columns that should be unique together

    @property
    def required(self) -> list[str]:
        return [f.name for f in self.fields if f.required]

    def template(self) -> pd.DataFrame:
        return pd.DataFrame([{f.name: f.example for f in self.fields}])

    def markdown(self) -> str:
        rows = ["| column | type | required | description | example |", "|---|---|---|---|---|"]
        for f in self.fields:
            rows.append(f"| {f.name} | {f.kind} | {'yes' if f.required else 'no'} | {f.description} | {f.example} |")
        return "\n".join(rows)


@dataclass
class ValidationReport:
    table: str
    rows_in: int = 0
    rows_out: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    dropped: dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict:
        return {"table": self.table, "ok": self.ok, "rows_in": self.rows_in, "rows_out": self.rows_out,
                "errors": self.errors, "warnings": self.warnings, "dropped": self.dropped}

    def markdown(self) -> str:
        lines = [f"### {self.table}: {'OK' if self.ok else 'FAILED'} ({self.rows_out} of {self.rows_in} rows kept)"]
        lines += [f"- error: {e}" for e in self.errors]
        lines += [f"- warning: {w}" for w in self.warnings]
        lines += [f"- dropped {n} rows: {why}" for why, n in self.dropped.items() if n]
        return "\n".join(lines)


def apply_mapping(raw: pd.DataFrame, columns: dict[str, str | None],
                  value_maps: dict[str, dict[str, str]] | None = None) -> pd.DataFrame:
    """Rename source columns to schema names and translate coded values.

    columns: {schema_column: source_column}. Missing source columns are left
    for ``validate`` to report. value_maps: {schema_column: {source_value: value}},
    matched case-insensitively after trimming.
    """
    out = pd.DataFrame(index=raw.index)
    for target, source in columns.items():
        if source and source in raw.columns:
            out[target] = raw[source]
    for col, mapping in (value_maps or {}).items():
        if col in out.columns:
            m = {str(k).strip().lower(): v for k, v in mapping.items()}
            out[col] = out[col].map(lambda x: m.get(str(x).strip().lower(), x))
    return out


def validate(df: pd.DataFrame, schema: Schema) -> tuple[pd.DataFrame, ValidationReport]:
    """Coerce types, drop unusable rows and say why. Never silently changes values."""
    rep = ValidationReport(schema.name, rows_in=len(df))
    missing = [c for c in schema.required if c not in df.columns]
    if missing:
        rep.errors.append(f"missing required columns: {missing}")
        return df.iloc[0:0], rep
    df = df.copy()
    bad = pd.Series(False, index=df.index)
    for f in schema.fields:
        if f.name not in df.columns:
            continue
        col = df[f.name]
        if f.kind in ("int", "float"):
            conv = pd.to_numeric(col, errors="coerce")
        elif f.kind in ("date", "datetime"):
            conv = pd.to_datetime(col, errors="coerce", format="mixed")
        else:
            conv = col.astype("string").str.strip()
            conv = conv.where(conv != "", pd.NA)
        unparsable = conv.isna() & col.notna()
        empty = conv.isna()
        if f.required:
            n = int(empty.sum())
            rep.dropped[f"{f.name} empty or not a valid {f.kind}"] = n
            bad |= empty
        elif f.kind != "text" and unparsable.any():  # a blank text cell is just empty
            rep.warnings.append(f"{int(unparsable.sum())} values in {f.name} could not be read as {f.kind}")
        if f.min_value is not None:
            low = conv.notna() & (conv < f.min_value)
            rep.dropped[f"{f.name} below {f.min_value}"] = int(low.sum())
            bad |= low
        if f.allowed is not None:
            unknown = conv.notna() & ~conv.isin(f.allowed)
            if unknown.any():
                vals = sorted(conv[unknown].astype(str).unique().tolist())[:10]
                rep.dropped[f"{f.name} not one of {f.allowed} (e.g. {vals})"] = int(unknown.sum())
                bad |= unknown
        if f.kind == "date":
            conv = conv.dt.date.astype("string")
        if f.kind == "int":
            conv = conv.round().astype("Int64")
        df[f.name] = conv
    df = df[~bad]
    if schema.key:
        dup = df.duplicated(subset=schema.key, keep="first")
        rep.dropped[f"duplicate {schema.key}"] = int(dup.sum())
        df = df[~dup]
    rep.rows_out = len(df)
    if rep.rows_in and rep.rows_out / rep.rows_in < 0.5:
        rep.errors.append("more than half the rows were dropped; check the column mapping")
    return df.reset_index(drop=True), rep
