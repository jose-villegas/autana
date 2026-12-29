"""The case as a 3D figure: translucent walls, screen, IMU and both axis sets, from the built board's board.toml.

Device axes: x right, y up the screen, z out of the glass; millimetres; origin at the glass centre.
A pose is a 3x3 matrix whose columns are the device axes in the figure's world axes; world z is up.
DeviceAnimation is the input figures' one animation: the posed device with its direction vectors on the left,
scalar signals over time on the right, a time cursor in sync.
"""
import sys
from pathlib import Path

import numpy as np
from matplotlib.lines import Line2D
from matplotlib.transforms import offset_copy
from mpl_toolkits.mplot3d.art3d import Poly3DCollection

from build.c_header import read_define
from docs.plot_style import (FAINT, CLIP_FPS, INK, LABEL_SIZE, MUTED, SLOTS, TITLE_SIZE, figure, save_animation,
                             style_axes)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "device"))

from board import PANEL_WIDTH, chip_axes, load_board, screen_label_axes  # noqa: E402

DISPLAY_HEADER = Path(__file__).resolve().parents[2] / "main" / "display" / "display.h"
CORNER_SEGMENTS = 8
BODY_ALPHA = 0.22
# The PCB is a faint reference behind the IMU, inside the translucent case.
PCB_ALPHA = 0.4
GLASS_ALPHA = 0.5
# Buttons and openings: the body's grey, a little denser than the walls, so they read without going dark.
FEATURE_ALPHA = 0.5
GLASS = MUTED
BODY = FAINT
IMU = INK
CHIP_AXES = SLOTS[0]
SCREEN_AXES = SLOTS[2]
EDGE_WIDTH = 0.2
# Axis arrow length as a share of the case height.
AXIS_SHARE = 0.32
ARROW_RATIO = 0.15
LABEL_PAST = 1.12
WORLD_DOWN = np.array([0.0, 0.0, -1.0])
VIEW_ELEVATION = 22
VIEW_AZIMUTH = -60
ANIMATION_DPI = 80
ANIMATION_SIZE = (10, 5.4)
# Vector unit length and scene margin as shares of the case height.
VECTOR_SHARE = 0.5
MARGIN_SHARE = 0.05
# The cube projection leaves room around its inscribed sphere without this zoom.
SCENE_ZOOM = 1.6
# A sphere clears every case pose; vectors start this share of the case height beyond it.
BESIDE_SHARE = 0.1
# Figure shares: the scene on the left, the signal plots stacked on the right, the legend under both.
SCENE = (0, 0.08, 0.62, 0.84)
PLOTS = (0.68, 0.2, 0.3, 0.64)
PLOT_GAP = 0.1
CENTRED_SCENE = (0, 0.06, 0.51, 0.86)
CENTRED_SCREEN_LABEL_OFFSET = (11, 4)  # points clear of the centred vectors
TITLED_PLOTS = (0.56, 0.18, 0.41, 0.58)
TITLED_PLOT_GAP = 0.16
PLOT_TITLE_Y = 1.27
TITLE_Y = 0.94
LEGEND_Y = 0.02
LEGEND_COLUMNS = 6


def rounded_outline(width, height, radius):
    """Plan-view outline, counter-clockwise from the right edge, first point repeated last."""
    points = []
    for quarter, (sx, sy) in enumerate(((1, 1), (-1, 1), (-1, -1), (1, -1))):
        centre = np.array([sx * (width / 2 - radius), sy * (height / 2 - radius)])
        for step in range(CORNER_SEGMENTS + 1):
            angle = np.pi / 2 * (quarter + step / CORNER_SEGMENTS)
            points.append(centre + radius * np.array([np.cos(angle), np.sin(angle)]))
    return np.array(points + points[:1])


def box_faces(centre, size):
    half = np.abs(size) / 2
    corners = np.array([[sx, sy, sz] for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)]) * half + centre
    quads = ((0, 1, 3, 2), (4, 5, 7, 6), (0, 1, 5, 4), (2, 3, 7, 6), (0, 2, 6, 4), (1, 3, 7, 5))
    return [corners[list(q)] for q in quads]


class DeviceModel:
    """The device's faces and axes in device axes, built once from the board geometry."""

    def __init__(self):
        board = load_board()
        device, case, screen, imu = board["device"], board["case"], board["screen"], board["imu"]
        self.height = case["height_mm"]
        self.depth = case["depth_mm"]
        self.width = case["width_mm"]
        self.radius = np.linalg.norm((self.width, self.height, self.depth)) / 2
        # The package sits on the PCB's back face.
        self.imu_centre = np.array((imu["centre_x_mm"], imu["centre_y_mm"],
                                    -(device["depth_mm"] + imu["size_z_mm"] / 2)))
        self.chip_axes = np.array(chip_axes(board), dtype=float)
        # The code's screen axes x right, y down, z out: minus where imu_axes_screen() sends the chip axes,
        # because the chip reads specific force (up) and the code calls that vector down.
        self.screen_axes = -np.array(screen_label_axes(board), dtype=float)
        # The case wall follows the module outline.
        case_corner = device["corner_radius_mm"] + (self.width - device["width_mm"]) / 2
        outline = rounded_outline(self.width, self.height, case_corner)
        front = np.c_[outline, np.zeros(len(outline))]
        back = np.c_[outline, np.full(len(outline), -self.depth)]
        screen_corner = read_define(DISPLAY_HEADER, "DISPLAY_PANEL_CORNER_RADIUS") * screen["width_mm"] / PANEL_WIDTH
        screen = rounded_outline(screen["width_mm"], screen["height_mm"], screen_corner)
        self.glass = np.c_[screen, np.zeros(len(screen))]
        self.case_outlines = (front, back)
        # rounded_outline keeps the same point count for every radius, pairing bezel ring vertices.
        self.body = [np.array([front[i], front[i + 1], other[i + 1], other[i]])
                     for other in (back, self.glass) for i in range(len(outline) - 1)] + [back]
        corners = np.array([(1, 1), (-1, 1), (-1, -1), (1, -1)]) * case["back_side_mm"] / 2
        square = np.vstack((corners, corners[:1]))
        radius = case["screw_radius_mm"]
        circle = rounded_outline(2 * radius, 2 * radius, radius)
        self.back_details = [np.c_[line, np.full(len(line), -self.depth)]
                             for line in [square] + [circle + corner for corner in corners]]
        pcb = rounded_outline(device["width_mm"], device["height_mm"], device["corner_radius_mm"])
        self.pcb = np.c_[pcb, np.full(len(pcb), -device["depth_mm"])]
        imu_size = np.array((imu["size_x_mm"], imu["size_y_mm"], imu["size_z_mm"]))
        self.imu = box_faces(self.imu_centre, self.chip_axes.T @ imu_size)

        self.buttons = []
        self.holes = []
        for feature in board["feature"]:
            x = self.width / 2 * (1 if feature["side"] == "right" else -1)
            size_y, size_z = feature["size_y"], feature["size_z"]
            y = feature["y"]
            z = -(device["depth_mm"] + size_z / 2) if feature.get("behind_pcb") else feature["z"]
            if feature["shape"] == "box":
                proud = feature["proud"]
                faces = box_faces((x + proud / 2, y, z), (proud, size_y, size_z))
                self.buttons.extend(faces)
            elif feature["shape"] == "hole":
                hole = rounded_outline(size_y, size_z, min(size_y, size_z) / 2) + (y, z)
                self.holes.append(np.c_[np.full(len(hole), x), hole])

    def to_device(self, screen_vector):
        """A vector in the code's screen axes as a device vector."""
        return np.asarray(screen_vector) @ self.screen_axes

    def draw(self, axis, pose, chip_axes=True, screen_axes=True, *, screen_label_offset=None):
        """Draw the posed device with computed_zorder=False and an optional screen label offset in points."""
        pose = np.asarray(pose)
        axis.add_collection3d(Poly3DCollection([face @ pose.T for face in self.body], facecolor=BODY,
                                               edgecolor="none", alpha=BODY_ALPHA))
        axis.add_collection3d(Poly3DCollection([self.glass @ pose.T], facecolor=GLASS, edgecolor=GLASS,
                                               alpha=GLASS_ALPHA))
        for line in (*self.case_outlines, *self.back_details):
            axis.plot(*(line @ pose.T).T, color=MUTED, linewidth=EDGE_WIDTH)
        axis.plot(*(self.pcb @ pose.T).T, color=MUTED, linewidth=EDGE_WIDTH, alpha=PCB_ALPHA)
        axis.add_collection3d(Poly3DCollection([face @ pose.T for face in self.imu],
                                               facecolor=IMU, edgecolor=IMU))
        axis.add_collection3d(Poly3DCollection([face @ pose.T for face in (*self.holes, *self.buttons)],
                                               facecolor=BODY, edgecolor=MUTED, linewidth=EDGE_WIDTH,
                                               alpha=FEATURE_ALPHA))
        length = AXIS_SHARE * self.height
        sets = ((chip_axes, pose @ self.imu_centre, self.chip_axes, "XYZ", CHIP_AXES, None),
                (screen_axes, np.zeros(3), self.screen_axes, "xyz", SCREEN_AXES, screen_label_offset))
        for shown, origin, vectors, names, colour, label_offset in sets:
            for vector, name in zip(vectors if shown else (), names):
                arrow = pose @ vector * length
                axis.quiver(*origin, *arrow, color=colour, arrow_length_ratio=ARROW_RATIO)
                label = axis.text(*(origin + arrow * LABEL_PAST), name, color=colour, fontsize=LABEL_SIZE, ha="center")
                if label_offset is not None:
                    x, y = label_offset
                    label.set_transform(offset_copy(axis.transData, fig=axis.figure, x=x, y=y, units="points"))


def legend_handles(*, chip_axes=True, screen_axes=True):
    """Legend entries for the axis sets drawn."""
    handles = []
    if chip_axes:
        handles.append(Line2D([], [], color=CHIP_AXES, label="Chip axes X Y Z"))
    if screen_axes:
        handles.append(Line2D([], [], color=SCREEN_AXES, label="Screen axes x y z"))
    return handles


def pose_from_down(down, yaw=0.0):
    """The pose that turns device vector `down` onto world down by the smallest rotation (Rodrigues), then `yaw`
    radians about world down's axis: a down vector cannot tell that turn, so the caller picks it."""
    down = np.asarray(down, dtype=float) / np.linalg.norm(down)
    axis = np.cross(down, WORLD_DOWN)
    sine, cosine = np.linalg.norm(axis), down @ WORLD_DOWN
    if sine < 1e-9:
        tilt = np.eye(3) if cosine > 0 else np.diag((1.0, -1.0, -1.0))
    else:
        k = axis / sine
        cross = np.array(((0, -k[2], k[1]), (k[2], 0, -k[0]), (-k[1], k[0], 0)))
        tilt = np.eye(3) + sine * cross + (1 - cosine) * cross @ cross
    turn = np.array(((np.cos(yaw), -np.sin(yaw), 0), (np.sin(yaw), np.cos(yaw), 0), (0, 0, 1)))
    return turn @ tilt


def facing_yaw(down, azimuth=VIEW_AZIMUTH):
    """The yaw for pose_from_down that turns the glass towards a camera at `azimuth` degrees."""
    normal = pose_from_down(down) @ np.array([0.0, 0.0, 1.0])
    return np.radians(azimuth) - np.arctan2(normal[1], normal[0])


class DeviceAnimation:
    """The posed device with direction vectors on the left and scalar signal plots on the right, in sync.

    Fill and style each of `plots` (top first) before saving; `frame` redraws the scene and moves every plot's
    time cursor. Vectors are (start, vector, colour, width) in world axes, millimetres.
    For centred vectors, vector_units is the longest vector in multiples of unit. Supply plot_titles for
    one plot per title with room for a legend above each. Without titles, the default is one plot.
    """

    def __init__(self, model, plots=None, *, centred=False, vector_units=1, plot_titles=None):
        if plot_titles is not None:
            if plots is not None and plots != len(plot_titles):
                raise ValueError("plots must match the number of plot titles")
            plots = len(plot_titles)
        elif plots is None:
            plots = 1
        if plots < 1:
            raise ValueError("DeviceAnimation needs at least one plot")
        self.model = model
        self.screen_label_offset = CENTRED_SCREEN_LABEL_OFFSET if centred else None
        self.fig = figure(ANIMATION_SIZE)
        self.fig.set_layout_engine(None)
        # Arrows draw over the translucent device in call order, not depth order, so their colours stay true.
        self.scene = self.fig.add_axes(CENTRED_SCENE if centred else SCENE, projection="3d", computed_zorder=False)
        left, bottom, width, height = TITLED_PLOTS if plot_titles else PLOTS
        gap = TITLED_PLOT_GAP if plot_titles else PLOT_GAP
        each = (height - gap * (plots - 1)) / plots
        self.plots = [self.fig.add_axes((left, bottom + (plots - 1 - row) * (each + gap), width, each))
                      for row in range(plots)]
        for plot, title in zip(self.plots, plot_titles or ()):
            style_axes(plot, title, title_y=PLOT_TITLE_Y)
        self.cursors = [plot.axvline(0, color=INK, linewidth=1) for plot in self.plots]
        self.title = self.fig.text(0.5, TITLE_Y, "", ha="center", fontsize=TITLE_SIZE, color=INK)
        self.unit = VECTOR_SHARE * model.height
        away = model.radius + BESIDE_SHARE * model.height
        reach = max(model.radius, self.unit * vector_units) if centred else away + self.unit
        self.extent = reach + MARGIN_SHARE * model.height
        right = np.radians(VIEW_AZIMUTH + 90)
        right = away * np.array([np.cos(right), np.sin(right), 0.0])
        # World down is drawn on the right, centred on the device's height; the device's own motion on the left.
        self.beside = right + (0, 0, self.unit / 2)
        self.left = -right

    def legend(self, handles):
        self.fig.legend(handles=handles, loc="lower center", bbox_to_anchor=(0.5, LEGEND_Y),
                        ncol=min(len(handles), LEGEND_COLUMNS), fontsize=LABEL_SIZE, frameon=False)

    def frame(self, pose, vectors, time, title, azimuth=VIEW_AZIMUTH, **axes):
        """Draw one frame: the device in `pose` (draw's axis-set switches in `axes`), then the vectors over it."""
        scene, extent = self.scene, self.extent
        scene.cla()
        scene.set_axis_off()
        for setter in (scene.set_xlim, scene.set_ylim, scene.set_zlim):
            setter(-extent, extent)
        scene.set_box_aspect((1, 1, 1), zoom=SCENE_ZOOM)
        scene.view_init(elev=VIEW_ELEVATION, azim=azimuth)
        self.model.draw(scene, pose, screen_label_offset=self.screen_label_offset, **axes)
        for start, vector, colour, width in vectors:
            scene.quiver(*start, *vector, color=colour, arrow_length_ratio=ARROW_RATIO, linewidth=width)
        self.title.set_text(title)
        for cursor in self.cursors:
            cursor.set_xdata([time] * 2)

    def save(self, output, frames, draw_frame, fps=CLIP_FPS):
        self.fig.set_dpi(ANIMATION_DPI)
        save_animation(self.fig, draw_frame, frames, output, fps)
