"""The reference scores render_compare reports: their order, labels, display
precision and log-line form. Kept free of numpy so report readers load
without the scoring packages."""

from dataclasses import dataclass

REFERENCE_SCORES = (
    ("mean_delta_e", "Mean dE76", ".3f"),
    ("p95_delta_e", "p95 dE76", ".3f"),
    ("blurred_delta_e", "Blurred dE76", ".3f"),
    ("mean_flip", "Mean FLIP", ".4f"),
    ("ssim_luma", "Luma SSIM", ".4f"),
    ("edge_delta_e", "Edge dE76", ".3f"),
    ("interior_delta_e", "Interior dE76", ".3f"),
)
EDGE_SHARE = ("edge_share", "edge share", ".4f")
REFERENCE_IMAGE_SCORES = REFERENCE_SCORES[:-2]
REFERENCE_MEAN_SCORES = tuple(score for score in REFERENCE_IMAGE_SCORES if score[0] != "p95_delta_e")


@dataclass
class ReferenceStats:
    """Perceptual error of a host render against an offline reference."""

    mean_delta_e: float | None = None
    p95_delta_e: float | None = None
    ssim_luma: float | None = None
    blurred_delta_e: float | None = None
    mean_flip: float | None = None
    edge_delta_e: float | None = None
    interior_delta_e: float | None = None
    edge_share: float | None = None

    def cells(self, columns=REFERENCE_SCORES, missing="-"):
        """Render the selected scores in their shared display precision."""
        return [format(value, precision) if (value := getattr(self, field)) is not None else missing
                for field, _, precision in columns]


def reference_line(label, stats):
    """The frame-mean line averages the frames' own p95 values."""
    columns = (*REFERENCE_SCORES, EDGE_SHARE)
    scores = ", ".join(f"{name} {cell}" for (_, name, _), cell in zip(columns, stats.cells(columns)))
    return f"{label}: {scores}"


def parse_reference_lines(text: str) -> dict[str, ReferenceStats]:
    """Read score lines by label, including captures with missing scores."""
    fields = {label.casefold(): field for field, label, _ in (*REFERENCE_SCORES, EDGE_SHARE)}
    scores = {}
    for line in text.splitlines():
        label, separator, cells = line.rpartition(": ")
        if not separator:
            continue
        values = {}
        for cell in cells.split(", "):
            name, _, value = cell.rpartition(" ")
            field = fields.get(name.casefold().replace("deltae76", "de76"))
            if field:
                values[field] = None if value == "-" else float(value)
        if values:
            scores[label] = ReferenceStats(**values)
    return scores
