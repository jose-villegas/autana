"""Views from probes spread through the scene camera's region or the source bounds.

Selection places jittered probes on a grid, moves probes away from surfaces, and drops those still inside.
Each probe has six cube faces. The greedy pick keeps faces that cover additional target triangles.
Every triangle occludes, and a ray query with a hit filter lets rays through cut-out texels.

Placement follows DDGI's probe classification and relocation (Majercik et al. 2021). A probe is inside
when more than BACKFACE of its hits are back faces, or too close when a front face would clip its views.
Either moves at most RELOCATE of a cell first. A training probe that still looks out through the backs of one-sided
walls, or has no ground under it, draws another position in its cell, and one in a closed room is dropped (linked).
The pick uses lazy greedy maximum coverage (Minoux 1978).
"""

import heapq
from typing import NamedTuple

import numpy as np

from r3d.geometry import face_normals
from r3d.poses import camera_rays
from r3d.ray_query import LAUNCH, RayQuery, chunks

# Rays each probe casts to classify itself.
RAYS = 32
# Share of those rays hitting back faces past which the probe is inside geometry.
BACKFACE = 0.25
# Farthest a probe moves off a wall or out of geometry, as a share of its cell.
RELOCATE = 0.45
# Share of a training probe's sight on the backs of one-sided triangles past which it looks out from behind a wall: the
# fit may then move that wall past it. Probes of a closed room show next to none, so any share between serves.
BACK_VIEW = 0.05
# Rays that share is measured with: a twentieth of the sphere is about a hundred of them.
VIEW_RAYS = 2048
# How far the rays that look for ground under a probe lean: wide enough that neither a crack nor a rail decides.
GROUND_CONE = 0.1
# Share of the source's shown triangles that probes over its ground must show for it to be a place one stands in. Bistro
# and Sponza show 92% and 100%; a single model shows half or less, and is seen from all around.
GROUND_SHOWS = 0.75
# Most the spacing shrinks by at a time to fill the cells over ground.
SPACING_STEP = 0.98
# Positions a training probe's cell tries before it goes without.
DRAWS = 16
# Jittered probe sets that only join training probes to one another: without them a roof with no straight line to the
# street counts as cut off.
STONE_SETS = 2
# Largest offset of a probe from its cell centre, as a share of the cell.
JITTER = 0.4
# Nearest front face a probe may have, in near planes: nearer, its faces clip the surface into holes.
MIN_FRONT_NEARS = 2.0
# Probe spacing without geometry.probes.spacing, in near planes: while imports keep their source's units, the
# camera's near plane is the one length every scene states; a world-unit constant once imports share one unit.
PROBE_SPACING_NEAR_PLANES = 32.0
# Near plane for a source without a scene camera, as a share of its bounds diagonal.
PROBE_NEAR_SHARE = 1e-3
# Most probes a region gets; a finer spacing widens to stay under it.
PROBE_COUNT_MAX = 1024
# Cube face field: tan of 45 degrees.
FACE_LENS = 1.0
# Off vertical, so camera_basis (world +y up) has a right vector for the up and down faces.
VERTICAL_NUDGE = 1e-4
FACES = ((1, 0, 0), (-1, 0, 0), (0, 1, VERTICAL_NUDGE), (0, -1, VERTICAL_NUDGE), (0, 0, 1), (0, 0, -1))
# Pixels a triangle needs in a view before the view counts it as shown.
MIN_PIXELS = 4
# Greedy selection stops when a face adds less than this share of the first face's gain.
PLATEAU = 0.01
# Square pixels a face is traced at to choose it; the kept faces render at geometry.probes.face.
SELECT_SIZE = 96
# Faces the held-out set keeps, to count holes over without fitting on them.
HELD_OUT_FACES = 48
# A kept face's square size in pixels without geometry.probes.face.
PROBE_FACE = 192


def spacing_for(lo, hi, spacing, near):
    """The probe spacing: `spacing`, or PROBE_SPACING_NEAR_PLANES near planes without one, widened until the box
    lo..hi holds at most PROBE_COUNT_MAX cells."""
    spacing = PROBE_SPACING_NEAR_PLANES * near if spacing is None else spacing
    extent = np.maximum(np.asarray(hi, dtype=float) - np.asarray(lo, dtype=float), 0.0)
    while np.prod(np.maximum(np.ceil(extent / spacing), 1)) > PROBE_COUNT_MAX:
        spacing *= 2 ** (1 / 3)
    return spacing


def probe_points(lo, hi, spacing, seed):
    """(one point per `spacing` cell of the box lo..hi, jittered inside its cell; the cell's shortest side)."""
    lo, hi = np.asarray(lo, dtype=float), np.asarray(hi, dtype=float)
    cells = np.maximum(np.ceil((hi - lo) / spacing).astype(int), 1)
    step = (hi - lo) / cells
    grid = np.stack(np.meshgrid(*[np.arange(n) for n in cells], indexing="ij"), axis=-1).reshape(-1, 3)
    jitter = np.random.default_rng(seed).uniform(-JITTER, JITTER, grid.shape)
    return lo + (grid + 0.5 + jitter) * step, float(step.min())


def sphere_directions(count):
    """`count` near-even unit directions (Fibonacci sphere)."""
    i = np.arange(count) + 0.5
    polar = np.arccos(1 - 2 * i / count)
    azimuth = np.pi * (1 + 5 ** 0.5) * i
    return np.stack([np.cos(azimuth) * np.sin(polar), np.cos(polar), np.sin(azimuth) * np.sin(polar)], axis=1)


def probe_hits(query, normals, points):
    """Per probe and ray: hit, distance, and whether the hit face's back is toward the probe."""
    directions = sphere_directions(RAYS)
    rays = np.tile(directions, (len(points), 1))
    hit, distance, tri = query.first_hits(np.repeat(points, RAYS, axis=0), rays)
    back = hit & (np.einsum("ij,ij->i", normals[np.where(hit, tri, 0)], rays) > 0)
    shape = (len(points), RAYS)
    return hit.reshape(shape), np.where(hit, distance, np.inf).reshape(shape), back.reshape(shape), directions


def classify(query, normals, points, cell, near):
    """(moved points, state per probe: "kept", "inside" or "near"), moving each probe at most RELOCATE * cell
    through its nearest back face, or away from a front face nearer than MIN_FRONT_NEARS near planes, then testing
    again."""
    min_front = MIN_FRONT_NEARS * near
    moved = np.array(points, dtype=float)
    hit, distance, back, directions = probe_hits(query, normals, moved)
    for i in range(len(moved)):
        if back[i].mean() > BACKFACE:
            ray = np.argmin(np.where(back[i], distance[i], np.inf))
            moved[i] += directions[ray] * min(distance[i, ray] + min_front, RELOCATE * cell)
            continue
        front = np.where(hit[i] & ~back[i], distance[i], np.inf)
        ray = np.argmin(front)
        if front[ray] < min_front:
            moved[i] -= directions[ray] * min(min_front - front[ray], RELOCATE * cell)
    hit, distance, back, _ = probe_hits(query, normals, moved)
    front = np.where(hit & ~back, distance, np.inf).min(axis=1)
    state = np.where(back.mean(axis=1) > BACKFACE, "inside", np.where(front < min_front, "near", "kept"))
    return moved, state


def back_share(query, normals, walls, points):
    """The share of each point's sight, over VIEW_RAYS, on the backs of `walls` triangles."""
    directions = sphere_directions(VIEW_RAYS)
    share = []
    for point in points:
        hit, _, tri = query.first_hits(np.tile(point, (VIEW_RAYS, 1)), directions)
        away = np.einsum("ij,ij->i", normals[tri[hit]], directions[hit]) > 0
        share.append(np.count_nonzero(away & walls[tri[hit]]) / VIEW_RAYS)
    return np.array(share)


def over_ground(query, normals, walls, points):
    """Whether the rays leaning at most GROUND_CONE off straight down from each point (world +y up, as camera_basis
    has it) mostly end on the drawn side of a surface that faces up. A ray that ends on a wall's side has no say."""
    turn = sphere_directions(RAYS)
    lean = GROUND_CONE * np.sqrt((np.arange(RAYS) + 0.5) / RAYS) / np.hypot(turn[:, 0], turn[:, 2])
    down = np.stack([turn[:, 0] * lean, -np.ones(RAYS), turn[:, 2] * lean], axis=1)
    down = np.tile(down / np.linalg.norm(down, axis=1, keepdims=True), (len(points), 1))
    hit, _, tri = query.first_hits(np.repeat(points, RAYS, axis=0), down)
    tri = np.where(hit, tri, 0)
    drawn = hit & ~(walls[tri] & (np.einsum("ij,ij->i", normals[tri], down) > 0))
    up = np.abs(normals[tri][:, 1]) > GROUND_CONE
    ground, side = ((drawn & kind).reshape(-1, RAYS).sum(axis=1) for kind in (up, ~up))
    return 2 * ground > RAYS - side


def place(query, normals, lo, hi, spacing, near, seed, walls=None, ground=False, behind=True):
    """(one probe per `spacing` cell of the box lo..hi, each one's state): jittered, moved out of geometry and
    classified. With a walls mask, a probe classify keeps is "outside" the scene when `ground` asks for ground below
    (over_ground), and "behind" a wall past BACK_VIEW; it draws again in its cell, DRAWS positions at most."""
    points, cell = probe_points(lo, hi, spacing, seed)
    moved, state = classify(query, normals, points, cell, near)
    if walls is None:
        return moved, state

    def refused(cells):
        """The cells whose probe looks at the scene from outside it, their states set."""
        for reason, asked, passes in (("outside", ground, over_ground),
                                      ("behind", behind, lambda *seen: back_share(*seen) <= BACK_VIEW)):
            if not asked:
                continue
            held = cells[state[cells] == "kept"]
            state[held[~passes(query, normals, walls, moved[held])]] = reason
        return cells[np.isin(state[cells], ("outside", "behind"))]

    state = state.astype("<U7")
    again = refused(np.arange(len(points)))
    for draw in range(1, DRAWS):
        if not len(again):
            break
        points = probe_points(lo, hi, spacing, (seed, draw))[0][again]
        moved[again], drawn = classify(query, normals, points, cell, near)
        state[again] = np.where(drawn == "kept", drawn, state[again])
        again = refused(again)
    return moved, state


def ground_spacing(query, normals, lo, hi, spacing, near, seed, walls):
    """`spacing`, tightened until the cells over ground hold about as many probes as all cells hold at `spacing`: what
    is refused outside the scene is spent inside it. PROBE_COUNT_MAX bounds those probes, not the cells."""
    wanted = np.count_nonzero(place(query, normals, lo, hi, spacing, near, seed)[1] == "kept")
    tried = []
    while True:
        state = place(query, normals, lo, hi, spacing, near, seed, walls, ground=True, behind=False)[1]
        kept = np.count_nonzero(state == "kept")
        tried.append((abs(kept - wanted), -spacing))
        if kept >= wanted or not kept:
            return -min(tried)[1]
        spacing *= min((kept / wanted) ** (1 / 3), SPACING_STEP)


def linked(solid, points, stones, width):
    """Which of `points` belong to their largest group joined by straight paths `width` across that meet no surface of
    `solid`, through other points or `stones`. A single ray would slip through the gaps between meshes into a room. Of
    two open places that no path joins, only the one with more points is kept."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    if not len(points):
        return np.zeros(0, bool)
    places = np.concatenate([points, stones])
    a, b = np.triu_indices(len(places), 1)
    along = places[b] - places[a]
    reach = np.linalg.norm(along, axis=1)
    along /= np.maximum(reach, np.finfo(float).tiny)[:, None]
    up = np.where(np.abs(along[:, 1:2]) < 0.9, (0.0, 1.0, 0.0), (1.0, 0.0, 0.0))
    aside = np.cross(along, up)
    aside /= np.maximum(np.linalg.norm(aside, axis=1), np.finfo(float).tiny)[:, None]
    over = np.cross(along, aside)
    clear = np.ones(len(a), bool)
    for offset in (0 * aside, aside, -aside, over, -over):
        left = np.flatnonzero(clear)
        for start, size in chunks(len(left), LAUNCH):
            rows = left[start:start + size]
            hit, distance, _ = solid.first_hits(places[a[rows]] + width / 2 * offset[rows], along[rows])
            clear[rows] = ~(hit & (distance < reach[rows]))
    joined = coo_matrix((np.ones(np.count_nonzero(clear)), (a[clear], b[clear])), shape=(len(places),) * 2)
    group = connected_components(joined, directed=False)[1][:len(points)]
    return group == np.bincount(group).argmax()


def place_training(query, positions, tris, lo, hi, spacing, stone_spacing, near, seed, walls=None, ground=False):
    """place for the training role: a kept probe that no path a near plane wide joins to the others is "closed", in a
    room. Every triangle blocks such a path, cut-out texels too. Its stones stand `stone_spacing` apart."""
    normals = face_normals(positions, tris)[0]
    moved, state = place(query, normals, lo, hi, spacing, near, seed, walls, ground)
    if walls is not None:
        stones = [place(query, normals, lo, hi, stone_spacing, near, (seed, DRAWS + k)) for k in range(STONE_SETS)]
        kept = np.flatnonzero(state == "kept")
        free = linked(RayQuery(positions, tris), moved[kept],
                      np.concatenate([at[fate == "kept"] for at, fate in stones]), near)
        state[kept[~free]] = "closed"
    return moved, state


def cube_poses(points):
    """Six (eye, forward) poses per point, in FACES order."""
    return [np.concatenate([point, np.asarray(face, dtype=float)]) for point in points for face in FACES]


def region_poses(query, normals, lo, hi, spacing, near, seed):
    """(the cube faces of the region's kept probes, every probe's state)."""
    moved, state = place(query, normals, lo, hi, spacing, near, seed)
    return cube_poses(moved[state == "kept"]), state


def shown(query, triangles, poses, width, height, lens):
    """Per pose, (the triangles it shows at MIN_PIXELS or more, the share of its picture that meets a surface), one
    ray per pixel."""
    sets, shares = [], []
    for pose in poses:
        origins, directions = camera_rays(width, height, lens, pose[:3], pose[3:6], 1)
        hit, _, tri = query.first_hits(origins, directions)
        counts = np.bincount(tri[hit], minlength=triangles)
        sets.append(np.flatnonzero(counts >= MIN_PIXELS))
        shares.append(float(np.mean(hit)))
    return sets, shares


def stands_on_ground(query, normals, walls, points, wanted, trace):
    """Whether the probes over ground among `points` show GROUND_SHOWS of the `wanted` triangles all of them show;
    trace(poses) is each pose's triangles."""
    over = np.repeat(over_ground(query, normals, walls, points), len(FACES))
    everywhere, inside = np.zeros(len(wanted), bool), np.zeros(len(wanted), bool)
    for tris, stands in zip(trace(cube_poses(points)), over, strict=True):
        everywhere[tris] = True
        inside[tris] |= stands
    return np.count_nonzero(inside & wanted) >= GROUND_SHOWS * np.count_nonzero(everywhere & wanted)


def greedy_faces(sets, seen, plateau=PLATEAU, limit=None, worth=None):
    """Lazy greedy maximum coverage: (picked face indices, each pick's gain), picking the face that adds the most
    triangles not in `seen`, each counted at the face's `worth` (1 without), until a pick adds less than `plateau` of
    the first pick's gain."""
    seen = seen.copy()
    worth = [1] * len(sets) if worth is None else worth

    def gain_of(i):
        return int(np.count_nonzero(~seen[sets[i]])) * worth[i]

    heap = [(-gain_of(i), i) for i in range(len(sets))]
    heapq.heapify(heap)
    picked, gains = [], []
    while heap and (limit is None or len(picked) < limit):
        stale, i = heapq.heappop(heap)
        gain = gain_of(i)
        if gain != -stale:
            heapq.heappush(heap, (-gain, i))
            continue
        if gain == 0 or (gains and gain < plateau * gains[0]):
            break
        picked.append(i)
        gains.append(gain)
        seen[sets[i]] = True
    return picked, gains


class ProbeViews(NamedTuple):
    training: list  # (eye, forward) per kept cube face
    held_out: list
    record: dict
    face_lens: float = FACE_LENS


def select(positions, tris, region, near, spacing, seed, *, query=None, targets=None, walls=None,
           select_size=SELECT_SIZE, face_lens=FACE_LENS, held_out_faces=HELD_OUT_FACES):
    """Keep cube faces from probes in the region, or in the source bounds without one.
    The ray query is opaque by default. A targets mask limits which triangles count toward a face's gain.
    With `walls`, the triangles drawn from their front only, training probes stand inside the scene (place) and
    a face's gain is weighed by the share of its picture that shows the scene.
    Both roles start with no targets shown and trace at select_size and face_lens.
    """
    positions, tris = np.asarray(positions, dtype=float), np.asarray(tris)
    lo, hi = region if region is not None else (positions.min(axis=0), positions.max(axis=0))
    near = float(np.linalg.norm(np.ptp(positions, axis=0))) * PROBE_NEAR_SHARE if near is None else near
    if near <= 0:
        raise ValueError("probe source bounds have no extent")
    spacing = spacing_for(lo, hi, spacing, near)
    query = RayQuery(positions, tris) if query is None else query
    normals = face_normals(positions, tris)[0]
    unseen = np.zeros(len(tris), bool) if targets is None else ~np.asarray(targets, dtype=bool)
    record = {"spacing": spacing, "region": [list(map(float, lo)), list(map(float, hi))], "triangles": len(tris)}
    if targets is not None:
        record["targets"] = int(np.count_nonzero(~unseen))

    def trace(poses):
        return shown(query, len(tris), poses, select_size, select_size, face_lens)

    ground, train_spacing = False, spacing
    if walls is not None:
        moved, state = place(query, normals, lo, hi, spacing, near, seed)
        ground = stands_on_ground(query, normals, walls, moved[state == "kept"], ~unseen, lambda poses: trace(poses)[0])
        if ground:
            train_spacing = ground_spacing(query, normals, lo, hi, spacing, near, seed, walls)
    kept = {}
    for role, role_seed, start, limit, solid, role_spacing in (
            ("train", seed, unseen, None, walls, train_spacing),
            ("held_out", seed + 1, unseen, held_out_faces, None, spacing)):
        moved, state = place_training(query, positions, tris, lo, hi, role_spacing, spacing, near, role_seed, solid,
                                      ground)
        poses = cube_poses(moved[state == "kept"])
        sets, shares = trace(poses)
        picked, _ = greedy_faces(sets, start, limit=limit, worth=None if solid is None else shares)
        covered = start.copy()
        for i in picked:
            covered[sets[i]] = True
        kept[role] = [poses[i] for i in picked]
        record[role] = {"probes": len(state), "inside": int(np.count_nonzero(state == "inside")),
                        "near": int(np.count_nonzero(state == "near")),
                        "behind": int(np.count_nonzero(state == "behind")),
                        "outside": int(np.count_nonzero(state == "outside")),
                        "closed": int(np.count_nonzero(state == "closed")), "faces": len(poses), "kept": len(picked),
                        "shown_after": int(np.count_nonzero(covered & ~unseen)), "spacing": role_spacing}
    record["train"]["ground"] = bool(ground)
    return ProbeViews(kept["train"], kept["held_out"], record, face_lens)
