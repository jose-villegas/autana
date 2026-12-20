#!/usr/bin/env python3
"""Render an undecimated import source with the scene's bake lighting.

    python launcher/tools/r3d/reference_render.py SCENE.scene.toml [--object NAME] --poses poses.txt --out DIR
        [--backend mitsuba --spp N --max-depth N [--sky hosek-wilkie]]

The poses file is the ``size``, ``lens`` and ``pose`` format emitted by
tools/anim/track_host.py.  Each pose writes a floating-point .npy image and
an RGB565-expanded PNG.  The renderer deliberately has no scene knowledge:
the scene supplies the object's source, lights, camera lens and pose path.

The default backend is the bake reference: the scene's bake lighting. ``--backend mitsuba`` traces the same
source, albedo, camera and lights as a path-traced reference (r3d.mitsuba_reference)
and shares the exposure, tone map and RGB565 conversion below. Only the bake backend reads `[bake].ao`.
"""

import argparse
import functools
import os
import pathlib
import shutil
import sys
from functools import partial
from typing import NamedTuple

import numpy as np
from PIL import Image

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import mesh_source, mitsuba_reference, ray_query
from r3d.cards import decide as card_decide, emit as card_emit
from r3d.geometry import corner_normals
from r3d.import_settings import load_scene
from r3d.light import (AlphaTest, coincident_faces, device_light, device_occlusion, hit_albedo, surface_table,
                       to_srgb8,
                       turned_frame)
from r3d.mesh_source import load_source, path_light_for, camera_filter
from r3d.objects.stacked_copies import unique_source
from r3d.poses import camera_rays, read_poses
from r3d.ray_query import RayQuery, chunks, joined, rows, vectors

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "render"))

from colour_maths import expand_565  # noqa: E402


def render_linear(source, job, scene, pose, width, height, lens, samples):
    """Return a linear RGB source render, supersampled then box filtered."""
    return trace(source, job, scene, pose, width, height, lens, samples)[0]


class DrawnHits(NamedTuple):
    """The camera rays' drawn hits: the index of each ray that has one (ascending), its location, the source triangle
    drawn there, its barycentric weights, its interpolated shading normal (None without corner normals) and whether
    its material is double-sided. Dr.Jit arrays from device_drawn_hits, NumPy rows from drawn_hit_rows."""
    rays: object
    where: object
    faces: object
    bary: object
    normal: object
    double: object


def device_drawn_hits(source, double_materials, origin, direction):
    """Each camera ray's first hit the device draws: a single-sided triangle seen from
    behind is culled (facing_away in r3d_triangle_tests.h) and the ray passes it, unless its twin wound the other way
    lies on it. Where a reduced source's two shells cross, the inner shell's back would otherwise show through the
    outer one. Hidden card materials (camera_filter) pass too."""
    import drjit as dr

    query = source.intersector
    mi = query.mi
    table = surface_table(source, mi)
    double = table.upload(("double", tuple(double_materials)),
                          np.isin(np.arange(len(source.textures)), double_materials))
    keep = camera_filter(source, alpha=False)
    keep = None if keep is None else keep.device(query)
    clip = getattr(source, "camera_clip", None)

    def shown(prim, d, active):
        a, b, c = query.corners(prim, active)
        front = dr.dot(dr.cross(b - a, c - a), d) < 0
        drawn = front | dr.gather(mi.Bool, double, dr.gather(mi.UInt32, table.tri_m, prim, active), active)
        twin = mi.Int32(-1) if table.twin is None else dr.gather(mi.Int32, table.twin, prim, active)
        return dr.select(drawn, mi.Int32(prim), twin)

    def passes(prim, where, d, active):
        face = shown(prim, d, active)
        through = face < 0
        if clip is not None:
            through |= clip(mi.UInt32(face), where, active & ~through)
        return through if keep is None else through | ~keep(prim, where, active)

    ray = query.rays(origin, direction)
    hit = query.device_hits(ray, passes=passes)
    rays = dr.compress(hit.valid)
    if not dr.width(rays):
        empty = mi.Float()
        return DrawnHits(rays, mi.Point3f(), mi.UInt32(), (empty, empty, empty),
                         None if table.normals is None else mi.Vector3f(), mi.Bool())
    where = dr.gather(type(hit.where), hit.where, rays)
    faces = mi.UInt32(shown(dr.gather(mi.UInt32, hit.prim, rays), dr.gather(type(ray.d), ray.d, rays), True))
    bary = query.barycentrics(faces, where)
    active = dr.full(mi.Bool, True, dr.width(rays))
    normal = table.normal(faces, bary, active) if table.normals is not None else None
    hits_double = dr.gather(mi.Bool, double, dr.gather(mi.UInt32, table.tri_m, faces))
    return DrawnHits(rays, where, faces, bary, normal, hits_double)


def drawn_hit_rows(source, double_materials, origin, direction):
    """device_drawn_hits for NumPy rays, in launches of at most LAUNCH rays, as NumPy DrawnHits."""
    import drjit as dr

    parts = []
    for start, size in chunks(len(origin), ray_query.LAUNCH):
        found = device_drawn_hits(source, double_materials, origin[start:start + size], direction[start:start + size])
        count = dr.width(found.rays)
        parts.append(DrawnHits(np.array(found.rays, np.int64).reshape(-1) + start, rows(found.where, count),
                               np.array(found.faces, np.int64).reshape(-1), rows(found.bary, count),
                               None if found.normal is None else rows(found.normal, count),
                               np.array(found.double, bool).reshape(-1)))
    if not parts:
        return DrawnHits(np.zeros(0, np.int64), np.zeros((0, 3)), np.zeros(0, np.int64), np.zeros((0, 3)),
                         None, np.zeros(0, bool))
    return DrawnHits(*(None if field[0] is None else np.concatenate(field) for field in zip(*parts)))


def drawn_hits(source, double_materials, origin, direction):
    """drawn_hit_rows as (locations, ray index, triangle)."""
    found = drawn_hit_rows(source, double_materials, origin, direction)
    return found.where, found.rays, found.faces


def primary_hit_rows(source, job, pose, width, height, lens, samples):
    """The camera rays of a pose and their NumPy DrawnHits."""
    origin, direction = camera_rays(width, height, lens, pose[:3], pose[3:], samples)
    double_materials = [i for i, name in enumerate(source.names) if name in job.settings.double_sided]
    return origin, direction, drawn_hit_rows(source, double_materials, origin, direction)


def device_ray_hits(source, job, origin, direction):
    """The drawn hits of NumPy rays and each hit's albedo, on the device: found and shaded in launches of at most
    LAUNCH rays and joined, each hit's ray counted over all of them. None and None where no ray hits."""
    import drjit as dr

    double_materials = [i for i, name in enumerate(source.names) if name in job.settings.double_sided]
    mi = source.intersector.mi
    table = surface_table(source, mi)
    hits, albedo = [], []
    for start, size in chunks(len(origin), ray_query.LAUNCH):
        found = device_drawn_hits(source, double_materials, origin[start:start + size], direction[start:start + size])
        if dr.width(found.rays):
            hits.append(found._replace(rays=found.rays + start))
            albedo.append(table.albedo(found.faces, found.bary, mi.Bool(True)))
    if not hits:
        return None, None
    found = DrawnHits(*(None if field[0] is None else tuple(map(joined, zip(*field))) if isinstance(field[0], tuple)
                        else joined(field) for field in zip(*hits)))
    return found, joined(albedo)


def primary_hits(source, job, pose, width, height, lens, samples):
    """The camera rays of a pose and what they hit, as drawn_hits finds it: (ray origins, directions, hit locations,
    the ray each hit belongs to, the source triangle hit, its bary-interpolated normal, its barycentrics, whether its
    material is double-sided)."""
    origin, direction, found = primary_hit_rows(source, job, pose, width, height, lens, samples)
    return origin, direction, found.where, found.rays, found.faces, found.normal, found.bary, found.double


def crossed_faces(source, job, pose, width, height, lens, samples):
    """The hidden faces the pose's camera rays pass on their way to what they draw, ascending. Hiding these alone
    draws the same hits, so with the source they settle the pose's picture, whatever else is hidden."""
    hidden = source.camera_hidden
    crossed = np.zeros(len(hidden), bool)
    origin, direction = camera_rays(width, height, lens, pose[:3], pose[3:], samples)
    double_materials = [source.names.index(name) for name in job.settings.double_sided]
    try:
        while len(origin):
            source.camera_hidden = crossed
            found = drawn_hit_rows(source, double_materials, origin, direction)
            # A ray meets a face and its reversed twin as one: either may be the side that hides.
            sides = np.column_stack([found.faces, source.twin[found.faces]])
            new = (sides >= 0) & hidden[sides] & ~crossed[sides]
            crossed = crossed.copy()
            crossed[sides[new]] = True
            rays = found.rays[new.any(axis=1)]
            origin, direction = origin[rays], direction[rays]
    finally:
        source.camera_hidden = hidden
    return np.flatnonzero(crossed)


def shade_rays(source, job, scene, origin, direction):
    """Per NumPy ray: (linear RGB, 1 where it hits the mesh else 0, the hit's albedo, its shading normal turned toward
    the ray's origin), zero where it misses. The rays stay on the device from their hits to each hit's colour
    (device_ray_hits, device_light); the light is gathered over every hit at once, so a hit's bounce samples depend on
    its place among them and not on how the rays were split. Every hemisphere term turns its directions per point
    (light.turned_frame)."""
    found, albedo = device_ray_hits(source, job, origin, direction)
    linear = np.zeros((len(origin), 3), dtype=float)
    covered = np.zeros(len(origin))
    shading = np.zeros((len(origin), 3), dtype=float)
    surface = np.zeros((len(origin), 3), dtype=float)
    if found is not None:
        radiance = device_light(found.where, found.normal, found.double, source.intersector, scene.lights,
                                job.bake.ray_offset, source.bounce, ao=job.bake.ao,
                                bounce_intensity=scene.indirect.intensity if source.bounce is not None else 1.0,
                                frame=turned_frame)
        rays = np.array(found.rays, np.int64).reshape(-1)
        normal = rows(found.normal, len(rays))
        covered[rays] = 1.0
        linear[rays] = rows(albedo * radiance, len(rays))
        surface[rays] = rows(albedo, len(rays))
        shading[rays] = normal * np.where((normal * direction[rays]).sum(axis=1) > 0, -1.0, 1.0)[:, None]
    return linear, covered, surface, shading


def trace(source, job, scene, pose, width, height, lens, samples, denoise=False):
    """(linear RGB, share of each pixel's subpixels that hit the mesh, the
    world-space shading normal per pixel turned toward the eye, averaged over
    the pixel's rays and zero where they all miss): shade_rays over the pose's camera rays, with `denoise` the colour
    passed through `denoised`."""
    origin, direction = camera_rays(width, height, lens, pose[:3], pose[3:], samples)
    linear, covered, surface, shading = shade_rays(source, job, scene, origin, direction)
    shape = (height, width, samples * samples, 3)
    shading = shading.reshape(shape).sum(axis=2)
    shading = shading / np.maximum(np.linalg.norm(shading, axis=2, keepdims=True), 1e-12)
    linear = linear.reshape(shape).mean(axis=2)
    if denoise:
        linear = denoised(linear, surface.reshape(shape).mean(axis=2), shading)
    return linear, covered.reshape(height, width, samples * samples).mean(axis=2), shading


def denoised(linear, albedo, normal):
    """`linear` through Open Image Denoise's ray-tracing filter (OIDN, pinned in requirements.txt) on the CPU,
    guided by the pixel's albedo and shading normal. The guides come from the primary rays alone, which carry no
    sampling noise, so OIDN takes them as they are (clean_aux) and only the colour is filtered."""
    import pyoidn

    def image(values):
        return np.ascontiguousarray(values, dtype=np.float32)

    out = pyoidn.denoise(image(linear), image(np.clip(albedo, 0.0, 1.0)), image(normal), hdr=True, clean_aux=True,
                         quality="high")
    return np.maximum(out.astype(np.float64), 0.0)


def occlusion_map(source, job, pose, width, height, lens, samples):
    """(the scene's local occlusion factor per pixel, 1 where open and where nothing is hit; the share of each pixel's
    subpixels that hit the mesh), box filtered like trace(). It is the factor `[bake].ao` scales the ambient and bounce
    light by, so the scene must set it."""
    if job.bake.ao is None:
        raise ValueError("the scene sets no [bake].ao")
    origin, _direction, found = primary_hit_rows(source, job, pose, width, height, lens, samples)
    factor = np.ones(len(origin))
    covered = np.zeros(len(origin))
    if len(found.rays):
        mi = source.intersector.mi
        covered[found.rays] = 1.0
        factor[found.rays] = np.array(device_occlusion(source.intersector, vectors(mi.Point3f, found.where),
                                                       vectors(mi.Vector3f, found.normal), mi.Bool(found.double),
                                                       job.bake.ao, job.bake.ray_offset, turned_frame),
                                      np.float64).reshape(-1)
    shape = (height, width, samples * samples)
    return factor.reshape(shape).mean(axis=2), covered.reshape(shape).mean(axis=2)


def covered_picture(foreground, covered, background):
    """Composite 8-bit foreground colours over the background by pixel coverage."""
    colour = np.array([background >> 16, (background >> 8) & 255, background & 255], dtype=float)
    lit = foreground * covered[..., None] + colour * (1.0 - covered[..., None])
    return np.round(lit).astype(np.uint8)


def device_picture(linear, covered, tonemap_white, background):
    """The tone-mapped mesh over the scene background, quantised to RGB565."""
    foreground = to_srgb8(linear, tonemap_white).astype(float)
    return expand_565(covered_picture(foreground, covered, background))


def source_for(scene, name=None, lit=True, hide_cards=False, hidden_cards=None):
    """The full-detail source of the scene object `name` (the first mesh renderer
    when None), alpha-tested per hit with that renderer's bake lighting; returns it with
    the object's job. `lit=False` skips lighting queries and the bounced-light tracer,
    which only the bake backend uses. Textures are float32 unless selecting cards, whose masks still need rays.
    `hide_cards` hides the source triangles represented by `geometry.cards` from camera rays (see lit_source)."""
    named = [item for item in scene.renderers if name in (None, item.object.name)]
    if not named:
        raise ValueError(f"the scene places no mesh renderer named {name!r}")
    return lit_source(named[0], scene, lit, hide_cards=hide_cards, hidden_cards=hidden_cards), named[0]


def lit_source(job, scene, lit=True, hide_cards=False, hidden_cards=None, variant=None):
    """Full-detail alpha-tested source with bake lighting, its rays and bounced light traced on `variant`
    (`ray_query.VARIANT` when None). `hide_cards` passes replaced triangles on camera rays; they still shadow and
    bounce light onto the surfaces behind them."""
    settings = job.settings
    selecting_cards = hide_cards and hidden_cards is None and settings.cards is not None
    renderer_variant = getattr(getattr(job, 'renderer', None), 'variant', None)
    budget = getattr(renderer_variant, 'triangles', None)
    from r3d.source.selection import select_source

    rules = {}
    planned = selecting_cards and settings.simplify and budget is not None

    def selected(source):
        from r3d.obj import alpha_tested

        nonlocal hidden_cards
        plan = select_source(job, scene, source, alpha_tested(source.textures), carve=True)
        hidden_cards = [shape['rule']['match'] for _, shape, _ in plan.accepted]
        return plan.source

    source = loaded(settings, np.float64 if lit or selecting_cards else np.float32, selected if planned else None)
    if selecting_cards and not planned and settings.meshes:
        _, _, rules = card_emit.card_rules(source, settings, carve=True)
    source.camera_hidden = (camera_hidden(source, settings, scene, hidden_cards, rules=rules, budget=budget)
                            if hide_cards else np.zeros(len(source.tri_v), bool))
    return traceable(source, job, scene, lit, variant)


def loaded(settings, dtype, selected=None):
    """The import's source with each surface once. `selected` drops the repeats itself, before it chooses cards."""
    source = load_source(settings, dtype)
    return unique_source(source, settings)[0] if selected is None else selected(source)


def traceable(source, job, scene, lit=True, variant=None):
    """`source` with what its rays and shading read: the alpha test, normals, twins and, when lit, its ray query and
    bounced light."""
    settings = job.settings
    source.alpha_test = AlphaTest(source, settings.alpha_keep) if settings.alpha_keep is not None else None
    source.corner_normals = corner_normals(source.p, source.tri_v)
    source.twin = coincident_faces(source.p, source.tri_v)[0]
    if not lit:
        return source
    source.intersector = RayQuery(source.p, source.tri_v, variant, hit_filter=source.alpha_test)
    source.bounce = path_light_for(source, job, scene, variant)
    return source


def camera_hidden(source, settings, scene=None, hidden_cards=None, *, rules=None, budget=None):
    """Source triangles hidden on camera rays, from the fit's card matches or card selection."""
    if hidden_cards is None:
        accepted, _ = card_emit.carded(source, settings, scene, rules or {}, budget=budget)
        hidden_cards = (shape['rule']['match'] for _, shape, _ in accepted)
    return card_decide.replaced_triangles(source, hidden_cards, keep_alpha=getattr(settings, 'alpha_keep', None))


@functools.cache
def reference_variant():
    """The variant a reference set traces on: the fastest this machine runs (mitsuba_reference.default_variant),
    `cuda_ad_rgb` where Mitsuba loads a scene on the GPU, else `llvm_ad_rgb`; `ray_query.VARIANT` without Mitsuba or
    without a JIT variant, where the ray query names what to install. Mitsuba is left on the variant it was on."""
    mi = mitsuba_reference.import_mitsuba()
    if mi is None:
        return ray_query.VARIANT
    current = mi.variant()
    try:
        found = mitsuba_reference.default_variant(mi)
        return found if ray_query.is_jit(found) else ray_query.VARIANT
    finally:
        if current is not None:
            mi.set_variant(current)


# A pose's files, as a set names them after the pose's index and a pose store after POSE_NAME.
POSE_SUFFIXES = (".png", ".linear.npy", ".normal.npy")
POSE_NAME = "pose"


def link_or_copy(source, target):
    target.unlink(missing_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


def render_sets(inputs, sets, store=None, progress=None, *, hidden_cards=None):
    """Renders each (poses file, folder) of `sets` with normals from `inputs` alone (a
    reference_set.ReferenceInputs: its `samples` rays per pixel side, denoised when it says so) from
    `reference_source`. Given a pose `store` (bake/produce.PoseStore), each pose
    is traced once per store folder: a pose the store holds is taken from it, the others are traced and put in it as
    each finishes, so a run cut short keeps the poses it traced, and each set folder is assembled from the store.
    Another card choice looks each pose up again by the hidden faces its own rays cross (crossed_faces).
    The poses are traced in this process (trace_here). progress() runs once per traced pose, store or not: a caller
    under a stage guard passes its progress call."""
    if store is not None:
        from bake.produce import DONE, keyed_folder, read_references
    plans = []
    for poses_path, out in sets:
        out = pathlib.Path(out)
        width, height, lens, near, poses = read_poses(poses_path)
        out.mkdir(parents=True, exist_ok=True)
        folders = [None] * len(poses) if store is None else [store.folder(width, height, lens, near, pose)
                                                             for pose in poses]
        missing = [index for index, folder in enumerate(folders) if folder is None or not (folder / DONE).is_file()]
        target = out if store is None else out / ".tracing"
        if missing:
            target.mkdir(exist_ok=True)
        plans.append((out, target, folders, missing, [poses[index] for index in missing], (width, height, lens)))

    shared = {}

    def share(source, job, plan):
        """Takes from the store each missing pose of `plan` that another card choice traced with the same faces
        crossed; returns the plan of the rest."""
        out, target, folders, missing, poses, size = plan
        left = []
        for index, pose in zip(missing, poses):
            held = store.traced(*size, pose, crossed_faces(source, job, pose, *size, inputs.samples))
            if (held / DONE).is_file():
                read_references(held)
                keyed_folder(folders[index], partial(copy_pose, held))
            else:
                shared[folders[index]] = held
                left.append((index, pose))
        print(f"worker reference_poses out={out} shared={len(missing) - len(left)} of {len(missing)}", flush=True)
        return out, target, folders, [index for index, _ in left], [pose for _, pose in left], size

    def traced(plan, index):
        """Puts the `index`th traced pose of `plan` in the store, then tells progress."""
        _out, target, folders, missing, _poses, _size = plan
        if store is not None:
            folder = keyed_folder(folders[missing[index]], lambda folder: [
                os.replace(target / f"{index:04d}{suffix}", folder / f"{POSE_NAME}{suffix}") for suffix in POSE_SUFFIXES])
            if folder in shared:
                keyed_folder(shared[folder], partial(copy_pose, folder))
        if progress is not None:
            progress()

    trace_here(inputs, plans, traced, hidden_cards=hidden_cards,
               share=share if store is not None and store.trace_key else None)
    if store is None:
        return
    for out, target, folders, _missing, _poses, _size in plans:
        shutil.rmtree(target, ignore_errors=True)
        for index, folder in enumerate(folders):
            read_references(folder)
            for suffix in POSE_SUFFIXES:
                link_or_copy(folder / f"{POSE_NAME}{suffix}", out / f"{index:04d}{suffix}")


def reference_source(job, scene, *, hidden_cards=None):
    """The source every pose of a reference set is traced from: lit, its accepted card materials hidden from camera
    rays (the fit makes them), on `reference_variant()`."""
    return lit_source(job, scene, hide_cards=True, hidden_cards=hidden_cards, variant=reference_variant())


def copy_pose(source, folder):
    """Link a stored pose's files into the store folder `folder`."""
    for suffix in POSE_SUFFIXES:
        link_or_copy(source / f"{POSE_NAME}{suffix}", folder / f"{POSE_NAME}{suffix}")


def trace_here(inputs, plans, traced, *, hidden_cards=None, share=None):
    """The poses of `plans` traced in this process, the source loaded and its bounced light built once for all of
    them only when one is missing; traced(plan, index) as each pose's files are written. The bounced-light tracer,
    which holds the source's textures a second time, is dropped before it returns, for the fit that follows in the
    process."""
    job, scene = inputs.job(), inputs.scene()
    source = None
    try:
        for plan in plans:
            out, target, folders, _missing, poses, (width, height, lens) = plan
            if not poses:
                continue
            if source is None:
                if hidden_cards is None and getattr(inputs, "window_selection", None):
                    from r3d.mesh_import import bake_geometry

                    hidden_cards = bake_geometry(*inputs.window_selection, carve=True, capture=False).card_matches
                source = reference_source(job, scene, hidden_cards=hidden_cards)
            if share is not None:
                plan = out, target, folders, _missing, poses, _size = share(source, job, plan)
                if not poses:
                    continue
            peak = render_poses(source, job, scene, poses, width, height, lens, inputs.samples, target,
                                normals=REFERENCE_NORMALS, done=lambda index, plan=plan: traced(plan, index),
                                denoise=inputs.denoise)
            print(f"worker reference_poses pid={os.getpid()} out={out} traced={len(poses)} of {len(folders)} "
                  f"pose_peak_pss_bytes={peak}", flush=True)
    finally:
        del source
        mesh_source.PATH_LIGHTS.clear()


# A reference pose writes its normals beside its picture: the fit reads both.
REFERENCE_NORMALS = True


def write_pose(source, job, scene, width, height, lens, samples, out, normals, occlusion, denoise, index, pose):
    """Trace one pose and write its files under `out`."""
    linear, covered, normal = trace(source, job, scene, pose, width, height, lens, samples, denoise)
    np.save(out / ("%04d.linear.npy" % index), linear)
    if normals:
        np.save(out / ("%04d.normal.npy" % index), normal.astype(np.float32))
    background = scene.camera.components["camera"].background
    if occlusion:
        factor, share = occlusion_map(source, job, pose, width, height, lens, samples)
        np.save(out / ("%04d.occlusion.npy" % index), factor.astype(np.float32))
        shade = np.round(np.iinfo(np.uint8).max * factor)[..., None]
        shown = covered_picture(shade, share, background)
        Image.fromarray(shown).save(out / ("%04d.occlusion.png" % index))
    picture = device_picture(linear, covered, scene.tonemap_white, background)
    Image.fromarray(picture).save(out / ("%04d.png" % index))


def render_poses(source, job, scene, poses, width, height, lens, samples, out, normals=False, occlusion=False,
                 done=None, denoise=False):
    """Trace the poses one after another in this process, which keeps the device busy alone: on the GPU a launch
    fills it, on the CPU Mitsuba's LLVM threads trace one pose on every core. done(index) is called as each pose's
    files are written. Returns the process's peak PSS after a pose."""
    from r3d.worker_pool import pss_bytes

    out = pathlib.Path(out)
    peak = 0
    for index, pose in enumerate(poses):
        write_pose(source, job, scene, width, height, lens, samples, out, normals, occlusion, denoise, index, pose)
        peak = max(peak, pss_bytes(os.getpid()))
        if done is not None:
            done(index)
    return peak


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene")
    parser.add_argument("--object", help="the scene's mesh renderer to render, lit as it is baked (default: the first)")
    parser.add_argument("--poses", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--samples", type=int, default=4, help="rays per pixel side (default 4)")
    parser.add_argument("--denoise", action="store_true",
                        help="pass each pose's colour through Open Image Denoise, as a fit recipe with denoise does")
    parser.add_argument("--skip", type=int, default=0, help="ignore this many leading poses")
    parser.add_argument("--normals", action="store_true", help="also write each pose's shading normals as NNNN.normal.npy")
    parser.add_argument("--occlusion", action="store_true",
                        help="also write each pose's local occlusion factor as NNNN.occlusion.png (white is open) and "
                             ".npy; the scene must set [bake].ao")
    parser.add_argument("--hide-cards", action="store_true",
                        help="camera rays pass materials accepted by geometry.cards, which still shadow and bounce light, "
                             "as in the fit's references")
    parser.add_argument("--backend", choices=("bake", "mitsuba"), default="bake",
                        help="bake: the scene's bake lighting (default); mitsuba: a path-traced reference")
    parser.add_argument("--spp", type=int, default=mitsuba_reference.DEFAULT_SPP, help="mitsuba: paths per pixel")
    parser.add_argument("--max-depth", type=int, default=mitsuba_reference.DEFAULT_DEPTH,
                        help="mitsuba: path depth, 2 is direct light only")
    parser.add_argument("--seed", type=int, default=0, help="mitsuba: sampler seed")
    mitsuba_reference.add_options(parser)
    args = parser.parse_args(argv)
    if args.samples < 1 or args.skip < 0:
        parser.error("--samples must be positive and --skip cannot be negative")
    if args.backend == "mitsuba" and (args.spp < 1 or args.max_depth < 1):
        parser.error("--spp and --max-depth must be positive")
    if args.backend == "mitsuba" and args.normals:
        parser.error("--normals is a bake backend output")
    if args.occlusion and args.backend != "bake":
        parser.error("--occlusion is a bake backend output")
    if args.hide_cards and args.backend != "bake":
        parser.error("--hide-cards is a bake backend option")
    if args.backend == "bake" and args.sky:
        parser.error("--sky needs --backend mitsuba")
    scene = load_scene(args.scene)
    width, height, lens, near, poses = read_poses(args.poses)
    poses = poses[args.skip :]
    if not poses:
        parser.error("--skip removes every pose")
    if scene.camera is None or scene.tonemap_white is None:
        parser.error("scene needs a camera and tone map")
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        source, job = source_for(scene, args.object, lit=args.backend == "bake", hide_cards=args.hide_cards)
    except ValueError as error:
        parser.error(str(error))
    path = None
    if args.backend == "mitsuba":
        path = mitsuba_reference.prepare(source, scene.lights, job.settings.double_sided, mitsuba_reference.sky_from(args),
                                         args.variant)
    if args.occlusion and job.bake.ao is None:
        parser.error("the scene sets no [bake].ao")
    if path is None:
        try:
            peak = render_poses(source, job, scene, poses, width, height, lens, args.samples, out, args.normals,
                                args.occlusion, denoise=args.denoise)
        except ValueError as error:
            parser.error(str(error))
        print(f"worker reference_poses pid={os.getpid()} out={out} pose_peak_pss_bytes={peak}", flush=True)
        return 0
    for index, pose in enumerate(poses):
        linear, covered = path.trace(pose, width, height, lens, near, args.spp, args.seed, args.max_depth)
        np.save(out / ("%04d.linear.npy" % index), linear)
        picture = device_picture(linear, covered, scene.tonemap_white, scene.camera.components["camera"].background)
        Image.fromarray(picture).save(out / ("%04d.png" % index))
    return 0


if __name__ == "__main__":
    sys.exit(main())
