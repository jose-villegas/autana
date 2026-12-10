"""Billboard-cloud import settings and limits."""


# Starting slab half-depth in source units.
CARD_EPSILON = 5.0
# Maximum slab doublings for groups whose baked masks miss the acceptance gates.
CARD_SLAB_DOUBLINGS = 3
# Score penalty per square source unit of card area.
CARD_AREA_COST = 0.03
# Maximum long side in source units, bounding affine UV error at close range.
CARD_MAX_SIDE = 128.0
# Surface samples drawn per source triangle.
SAMPLES_PER_TRIANGLE = 6
# Maximum spatial patches from which planes are proposed.
CANDIDATE_PATCHES = 400
# Minimum samples per candidate patch.
CANDIDATE_MIN_SAMPLES = 20
# Neighbourhood radius in source units at the starting slab half-depth; it doubles with it.
CARD_RADIUS = 90.0
# Maximum planes selected per material.
CARD_LIMIT = 256
# Score multiplier for projected area just outside the slab.
W_PENALTY = 10.0
# Per-card score floor in squared slab half-depths.
CARD_FLOOR_EPS2 = 16.0
# Minimum share of a material's surface samples its alpha test cuts, for automatic selection.
CARD_SEE_THROUGH_MIN = 1 / 3
# Probe weight's distance floor, in probe spacings: a sample nearer a probe weighs as one this far away.
PROBE_WEIGHT_FLOOR = 0.5
# Minimum share of probe-weighted opaque area for plane selection and baked-mask acceptance.
CARD_COVERED_MIN = 2 / 3
# Minimum mean silhouette overlap across training views for baked-mask acceptance.
CARD_SILHOUETTE_MIN = 0.40
# Number of evenly spaced azimuths in the camera-floor silhouette ring.
CARD_RING_VIEWS = 8
# Minimum mean silhouette overlap across the camera-floor ring.
CARD_RING_SILHOUETTE_MIN = 0.25
# Maximum share of the visible opaque mask with no matching source hit.
CARD_SPILL_MAX = 0.22
# Texels along the median parent card's long side in the first batch, setting the fit's texel size.
CARD_MASK_TEXELS = 32
# A far card's long side stays small enough for all crossed masks to share one page.
IMPOSTOR_TEXELS = 32
# Include diagonal views so a square cross-section differs from its axial view.
SYMMETRY_TURNS = 8
# Resolve silhouette changes at card scale while keeping each trace small.
SYMMETRY_PIXELS = 64
# Sample side views and overhead views without the pole, where azimuth is degenerate.
SYMMETRY_ELEVATIONS_DEGREES = (0, 30, 60)
# Allow small outline shifts from tessellation and pixel sampling.
SYMMETRY_TOLERANCE = 0.02
# Stored MASK1 levels, including level zero.
CARD_MIP_LEVELS = 3
# Copy match metadata for the represented source object names of a partial material.
CARD_MATCH_OBJECTS = "objects"

VIEWS_SIDE = 4
AXIAL_TURNS = 8
AXIAL_KEEP = AXIAL_TURNS // 2
