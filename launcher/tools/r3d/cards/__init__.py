"""Billboard-cloud import settings and limits."""


# Starting slab half-depth in source units.
CARD_EPSILON = 5.0
# Maximum slab doublings for groups whose baked masks miss the acceptance gates.
CARD_SLAB_DOUBLINGS = 3
# Slab depths a barred unit retries when its own misses a gate or the triangle cap, as multiples of that depth.
# Thinner slabs take far longer to fit and seldom help, so they are tried only when no thicker one passes.
UNIT_SLAB_RETRIES = ((2.0, 4.0), (0.5, 0.25))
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
# Matched masked parts share storage but each copy draws. Limit recovery so fixed
# cards leave room for object floors and shared-error refinement.
CARD_FALLBACK_SHARE = 0.10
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
# A clump's cards replace geometry that keeps few of its many pieces: two measured plants, simplified, draw 0.24 to 0.41
# of their pixels beside the source and overlap its outline by 0.33 to 0.52. Its cards may do no worse than that.
CLUMP_SPILL_MAX = 0.40
CLUMP_SILHOUETTE_MIN = 0.30
# Texels along the median parent card's long side in the first batch, setting the fit's texel size.
CARD_MASK_TEXELS = 32
# A far card's long side stays small enough for all crossed masks to share one page.
IMPOSTOR_TEXELS = 32
# Schaufler's validity bound for a planar stand-in: flattening it moves nothing by more than one output pixel.
IMPOSTOR_MAX_DEVIATION_PX = 1.0
# Stored MASK1 levels, including level zero.
CARD_MIP_LEVELS = 3
# Copy match metadata for the represented source object names of a partial material.
CARD_MATCH_OBJECTS = "objects"
# Pairs of source object name and unit ordinal, or a material match that excludes barred units.
CARD_MATCH_UNIT = "unit"
CARD_MATCH_EXCLUDE_UNITS = "exclude_units"
