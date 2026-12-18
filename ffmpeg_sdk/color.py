"""Video signal descriptions and linear-light transformations (100 nits = 1)."""

from __future__ import annotations

from dataclasses import dataclass

MATRIX = {"rgb": 0, "bt709": 1, "unknown": 2, "bt601": 6, "bt2020nc": 9}
RANGE = {"unknown": 0, "limited": 1, "full": 2}
PRIMARIES = {"bt709": 1, "unknown": 2, "bt601": 6, "bt2020": 9}
TRANSFER = {"bt709": 1, "unknown": 2, "linear": 8, "srgb": 13, "pq": 16, "hlg": 18}


@dataclass(frozen=True)
class Signal:
    """FFmpeg's reported tags and numeric identifiers, before any overrides."""

    format: str
    matrix: str
    range: str
    primaries: str
    transfer: str
    chroma_location: str
    bit_depth: int
    chroma_width_factor: int
    chroma_height_factor: int
    rgb: bool
    matrix_code: int
    range_code: int
    primaries_code: int
    transfer_code: int
    chroma_location_code: int


@dataclass(frozen=True)
class ColorSpec:
    matrix: str
    range: str
    primaries: str
    transfer: str

    def __post_init__(self):
        for key, table in zip(("matrix", "range", "primaries", "transfer"), _TABLES):
            if getattr(self, key) not in table:
                raise ValueError(f"Unsupported {key}: {getattr(self, key)}")

    @classmethod
    def _from_info(cls, info):
        return cls(
            *(
                next((k for k, v in table.items() if v == value), "unknown")
                for table, value in zip(
                    _TABLES, (info.matrix, info.range, info.primaries, info.transfer)
                )
            )
        )

    def _codes(self):
        return (
            MATRIX[self.matrix],
            RANGE[self.range],
            PRIMARIES[self.primaries],
            TRANSFER[self.transfer],
        )


_TABLES = MATRIX, RANGE, PRIMARIES, TRANSFER
BT709 = ColorSpec("bt709", "limited", "bt709", "bt709")
BT2020_PQ = ColorSpec("bt2020nc", "limited", "bt2020", "pq")
BT2020_HLG = ColorSpec("bt2020nc", "limited", "bt2020", "hlg")
SRGB = ColorSpec("rgb", "full", "bt709", "srgb")
LINEAR_SRGB = ColorSpec("rgb", "full", "bt709", "linear")


@dataclass(frozen=True)
class HDR10Metadata:
    """BT.2020 mastering display with D65 white. Luminances in cd/m²."""

    peak: float | None = 1000
    minimum: float | None = 0.005
    max_cll: int | None = 1000
    max_fall: int | None = 400
    xy: tuple[float, ...] | None = (0.708, 0.292, 0.170, 0.797, 0.131, 0.046, 0.3127, 0.3290)

    def _params(self):
        if None in (self.peak, self.minimum, self.max_cll, self.max_fall, self.xy):
            raise ValueError("Incomplete mastering or content-light metadata")
        if len(self.xy) != 8 or not all(0 <= x <= 1 for x in self.xy):
            raise ValueError("Expected red, green, blue and white xy chromaticities")

        def pair(i):
            return f"({round(self.xy[i] * 50000)},{round(self.xy[i + 1] * 50000)})"

        if not (
            0 <= self.minimum < self.peak <= 10000 and 0 <= self.max_fall <= self.max_cll <= 65535
        ):
            raise ValueError("Invalid HDR10 luminance")
        return (
            "hdr10=1:repeat-headers=1:colorprim=bt2020:transfer=smpte2084:"
            f"colormatrix=bt2020nc:master-display=G{pair(2)}B{pair(4)}"
            f"R{pair(0)}WP{pair(6)}L({round(self.peak * 10000)},"
            f"{round(self.minimum * 10000)}):max-cll={int(self.max_cll)},{int(self.max_fall)}"
        ).encode()


def _transfer(x, transfer, *, encode=False):
    import numpy as np

    x = np.maximum(x, 0)
    if transfer == "linear":
        return x
    if transfer == "pq":
        # SMPTE ST 2084. Keep intermediate powers in double precision.
        m, n = 2610 / 16384, 2523 / 32
        a, b, c = 3424 / 4096, 2413 / 128, 2392 / 128
        if encode:
            y = (x.astype(float) / 100) ** m
            return ((a + b * y) / (1 + c * y)) ** n
        y = x.astype(float) ** (1 / n)
        return 100 * (np.maximum(y - a, 0) / (b - c * y)) ** (1 / m)
    if transfer == "hlg" and not encode:
        # BT.2100 nominal 1000-nit display with system gamma 1.2.
        scene = np.where(
            x <= 0.5, x * x / 3, (np.exp((x - 0.55991073) / 0.17883277) + 0.28466892) / 12
        )
        return 10 * scene * (scene @ [0.2627, 0.6780, 0.0593])[..., None] ** 0.2
    if transfer == "srgb":
        if encode:
            return np.where(x <= 0.0031308, 12.92 * x, 1.055 * x ** (1 / 2.4) - 0.055)
        return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)
    if transfer == "bt709":
        if encode:
            return np.where(x < 0.018, 4.5 * x, 1.099 * x**0.45 - 0.099)
        return np.where(x < 0.081, x / 4.5, ((x + 0.099) / 1.099) ** (1 / 0.45))
    raise ValueError(f"Unsupported or missing transfer {transfer!r}, specify a color override")


def _quantize(encoded, dtype, dither):
    """Quantize nonlinear RGB with optional centered, channel-neutral Bayer offsets."""
    import numpy as np

    codes = encoded.clip(0, 1)
    codes *= np.iinfo(dtype).max
    if dither:
        if codes.ndim != 3 or codes.shape[-1] != 3:
            raise ValueError("Expected H x W x 3 RGB values")
        bayer = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]])
        # Broadcast one threshold row at a time without an image-sized mask.
        offsets = (bayer - 7.5) / 16
        columns = np.arange(codes.shape[1]) % 4
        for row in range(4):
            codes[row::4] += offsets[row, columns, None]
    return np.rint(codes, out=codes).astype(dtype)
