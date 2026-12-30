"""Producers are found from their literal declarations; the runner makes, checks and looks up what they declare."""
import contextlib
import io
import pathlib
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "docs"))
import figures_runner  # noqa: E402
import producer  # noqa: E402

from PIL import Image  # noqa: E402

# A producer that writes one PNG per name given after --out, in its colour. Before that it runs `prologue`.
SCRIPT = '''
import os, pathlib, sys, time
from PIL import Image
Producer = dict
PRODUCER = Producer(area="{area}", needs={needs!r}, outputs={outputs!r}, run={run!r}{extra})
{prologue}
out = pathlib.Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
for name in sys.argv[3:]:
    Image.new("RGB", (2, 2), {colour!r}).save(out / name)
'''
# A prologue that fails when another run holds the tree's busy file, so two runs at once fail one.
ALONE = '''
busy = pathlib.Path(__file__).parents[2] / "busy"
busy.open("x").close()
time.sleep(0.3)
busy.unlink()
'''
# A prologue that lists data/probe.c as the C a probe compiled, as figures.build_probe does under the runner.
PROBE = f'''
(pathlib.Path(os.environ["{figures_runner.DEPENDS_FOLDER}"]) / "probe.d").write_text("probe.o: data/probe.c\\n")
'''

# A prologue that lists tools/pack.py as a build would (render_scene.sh, build_pack.py) under the runner.
BUILT = f'''
(pathlib.Path(os.environ["{figures_runner.DEPENDS_FOLDER}"]) / "built.d").write_text("built: tools/pack.py\\n")
'''


class Tree:
    """A checkout outside git: producers under launcher/, committed images under docs/images/."""

    def __init__(self, directory):
        self.root = pathlib.Path(directory)
        self.images = self.root / "docs/images"
        self.images.mkdir(parents=True)

    def producer(self, name, images, names, colour="red", needs=("host",), extra="", prologue=""):
        """A producer of `images` (paths under docs/images/, all in one area's folder) that writes `names`;
        `extra` adds declaration fields."""
        area = images[0].split("/")[0]
        outputs = [image.removeprefix(area + "/") for image in images]
        path = self.root / "launcher" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(SCRIPT.format(area=area, needs=needs, outputs=tuple(outputs), run=("--out", "{out}", *names),
                                      colour=colour, extra=extra, prologue=prologue))

    def each_csv(self, *stems, image="{item}.png"):
        """data/<stem>.csv per stem, and launcher/a/one.py making fig/`image` once per csv."""
        for number, stem in enumerate(stems, 1):
            self.write(f"data/{stem}.csv", str(number))
        self.producer("a/one.py", ["fig/" + image], [image], extra=', each="glob:data/*.csv"')

    def each_bake(self, extra=""):
        """launcher/a/one.py making fig/<item>.png once per *.fit.bundle bake."""
        self.producer("a/one.py", ["fig/{item}.png"], ["{item}.png"], needs=("host", "bakes"),
                      extra=', each="bakes:*.fit.bundle"' + extra)

    def figures(self):
        return sorted(path.name for path in (self.images / "fig").iterdir())

    def write(self, name, text):
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(text)

    def commit(self, name, colour):
        (self.images / name).parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (2, 2), colour).save(self.images / name)

    def run(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(figures_runner, "find", lambda: producer.find(self.root)), \
                mock.patch.object(figures_runner, "ROOT", self.root), \
                mock.patch.object(figures_runner, "IMAGES", self.images), \
                mock.patch.object(figures_runner, "WORK", self.root / "work"), \
                mock.patch.object(figures_runner, "FINGERPRINTS", self.root / "fingerprints.json"), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = figures_runner.main(list(argv))
        return code, out.getvalue(), err.getvalue()


def drawn(*outputs):
    """Bakes as bake.bakes() finds them, keyed k1, k2, ..."""
    return [mock.Mock(output=output, suffix=pathlib.Path(output).suffix, key=f"k{number}")
            for number, output in enumerate(outputs, 1)]


@contextlib.contextmanager
def baking(found, lock=None, **fetch):
    """bake.bakes() finds `found`, the lock reads `lock` as it is now, and fetch_all is the yielded mock
    (returning {} unless `fetch` sets it up)."""
    from bake import bake
    with mock.patch.object(bake, "bakes", return_value=found), \
            mock.patch.object(bake, "read_lock", side_effect=lambda: {} if lock is None else lock), \
            mock.patch.object(bake, "fetch_all", **(fetch or {"return_value": {}})) as fetched:
        yield fetched


class DeclarationTests(unittest.TestCase):
    def parse(self, text):
        return producer.declaration(textwrap.dedent(text), "x.py")

    def test_a_literal_declaration_is_read_without_running_the_script(self):
        found = self.parse('''
            raise SystemExit("never imported")
            PRODUCER = Producer(area="math", needs=("host",), outputs=("a.png",), run=("--out", "{out}"))
        ''')
        self.assertEqual(found, producer.Producer("math", ("host",), ("a.png",), ("--out", "{out}")))

    def test_a_script_without_one_is_no_producer(self):
        self.assertIsNone(self.parse("print('hello')\n"))

    def test_rejected_declarations_name_the_script(self):
        for text in ('PRODUCER = Producer(area=AREA, needs=("host",), outputs=("a.png",))',
                     'PRODUCER = Producer(area="a", needs=("laser",), outputs=("a.png",))',
                     'PRODUCER = Producer(area="a", needs=("host",), outputs=("{item}.png",), each="scenes:*")',
                     'PRODUCER = Producer(area="a", needs=("host",), outputs=("a.png",), each="glob:d/*")',
                     'PRODUCER = Producer(area="a", needs=("host",), outputs=("{item}.png",))',
                     'PRODUCER = Producer(area="a", needs=("host",), outputs=("a.png",), run=("{item}",))',
                     'PRODUCER = Producer(area="a", needs=(), outputs=("a.png",))',
                     'PRODUCER = Producer(area="a", needs=("host",), outputs=())',
                     'PRODUCER = Producer(area="a", needs=("host",), outputs=("a.png",), run=("{scene}",))',
                     'PRODUCER = make_producer()'):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "^x.py: "):
                self.parse(text)

    def test_an_each_with_an_empty_query_is_rejected(self):
        for each in ("glob:", "bakes:"):
            with self.subTest(each=each), self.assertRaisesRegex(ValueError, "^x.py: each "):
                self.parse(f'PRODUCER = Producer(area="a", needs=("host",), outputs=("{{item}}.png",), each="{each}")')

    def test_item_in_run_is_accepted_with_an_each_and_every_need_is_known(self):
        found = self.parse('''
            PRODUCER = Producer(area="a", needs=("bakes", "gpu", "board"), outputs=("{item}.png",),
                                run=("{item}",), each="bakes:*.bundle")
        ''')
        self.assertEqual((found.needs, found.run), (("bakes", "gpu", "board"), ("{item}",)))

    def test_an_image_two_producers_declare_is_an_error(self):
        with tempfile.TemporaryDirectory() as directory:
            tree = Tree(directory)
            tree.producer("a/one.py", ["fig/x.png"], ["x.png"])
            tree.producer("b/two.py", ["fig/x.png"], ["x.png"])
            with self.assertRaisesRegex(ValueError, "fig/x.png: made by both"):
                producer.find(tree.root)

    def test_an_image_one_producer_names_and_another_globs_is_an_error(self):
        with tempfile.TemporaryDirectory() as directory:
            tree = Tree(directory)
            tree.producer("a/one.py", ["fig/*.png"], ["x.png"])
            tree.producer("b/two.py", ["fig/x.png"], ["x.png"])
            with self.assertRaisesRegex(ValueError, r"made by both launcher/a/one.py \(fig/\*.png\)"):
                producer.find(tree.root)


class TreeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tree = Tree(directory.name)


class RunnerTests(TreeTest):
    def test_build_copies_what_each_producer_declares(self):
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"])
        self.tree.producer("b/two.py", ["fig/two-*.png"], ["two-x.png", "two-y.png"])
        code, out, _ = self.tree.run("build")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.tree.figures(), ["one.png", "two-x.png", "two-y.png"])

    def test_check_reports_same_changed_new_and_orphan(self):
        self.tree.producer("a/one.py", ["fig/*.png"], ["same.png", "changed.png", "new.png"])
        self.tree.commit("fig/same.png", "red")
        self.tree.commit("fig/changed.png", "blue")
        self.tree.commit("fig/gone.png", "red")
        code, out, _ = self.tree.run("check")
        self.assertEqual(code, 1)
        lines = out.splitlines()
        self.assertIn("same fig/same.png", lines)
        self.assertIn("changed fig/new.png: new image", lines)
        self.assertTrue(any(line.startswith("changed fig/changed.png: frame 0") for line in lines), out)
        self.assertIn("orphan fig/gone.png: launcher/a/one.py no longer makes it", lines)

    def test_check_of_unchanged_images_exits_0(self):
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"])
        self.tree.commit("fig/one.png", "red")
        self.assertEqual(self.tree.run("check")[0], 0)

    def test_a_missing_or_undeclared_image_fails_the_run(self):
        self.tree.producer("a/one.py", ["fig/one.png", "fig/two.png"], ["one.png", "extra.png"])
        code, _, err = self.tree.run("build")
        self.assertEqual(code, 2)
        self.assertIn("missing fig/two.png", err)
        self.assertIn("undeclared fig/extra.png", err)

    def test_keep_going_makes_and_records_the_rest_and_leaves_a_failed_runs_images(self):
        self.tree.producer("a/bad.py", ["fig/bad.png"], ["bad.png"], prologue='sys.exit("broken")')
        self.tree.producer("a/good.py", ["fig/good.png"], ["good.png"])
        self.tree.commit("fig/bad.png", "blue")
        self.tree.commit("fig/good.png", "red")
        into = self.tree.root / "into"
        code, out, err = self.tree.run("build", "--into", str(into), "--changed", "--keep-going")
        self.assertEqual(code, figures_runner.SOME_FAILED)
        self.assertIn("launcher/a/bad.py failed (exit 1)", err)
        self.assertNotIn("orphan", out)
        self.assertTrue((into / "fig/good.png").is_file())
        self.assertEqual((into / "fig/bad.png").read_bytes(), (self.tree.images / "fig/bad.png").read_bytes())
        _, out, _ = self.tree.run("build", "--into", str(into), "--changed", "--keep-going")
        self.assertIn("unchanged launcher/a/good.py", out)
        self.assertNotIn("unchanged launcher/a/bad.py", out)

    def test_one_failed_run_stops_a_plain_build(self):
        self.tree.producer("a/bad.py", ["fig/bad.png"], ["bad.png"], prologue='sys.exit("broken")')
        self.tree.producer("a/good.py", ["fig/good.png"], ["good.png"])
        self.assertEqual(self.tree.run("build")[0], 2)
        self.assertFalse((self.tree.images / "fig").exists())

    def test_a_missing_input_stops_everything_before_any_run(self):
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"])
        script = self.tree.root / "launcher/a/one.py"
        script.write_text(script.read_text().replace('run=(', 'reads=("data/*.csv",), run=('))
        code, _, err = self.tree.run("build")
        self.assertEqual(code, 2)
        self.assertIn("reads data/*.csv, which matches no file", err)
        self.assertFalse((self.tree.root / "work").exists())

    def test_two_globs_that_make_one_image_fail_the_run(self):
        self.tree.producer("a/one.py", ["fig/x*.png"], ["xy.png"], colour="red")
        self.tree.producer("b/two.py", ["fig/*y.png"], ["xy.png"], colour="blue")
        code, _, err = self.tree.run("build")
        self.assertEqual(code, 2)
        self.assertIn("fig/xy.png: made by both launcher/a/one.py and launcher/b/two.py", err)
        self.assertFalse((self.tree.images / "fig").exists())

    def test_a_script_named_twice_runs_once(self):
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"])
        script = str(self.tree.root / "launcher/a/one.py")
        code, out, err = self.tree.run("build", script, script, "--jobs", "2")
        self.assertEqual(code, 0, err)
        self.assertIn("wrote 1 images", out)

    def test_area_selects_its_producers_only(self):
        self.tree.producer("a/one.py", ["math/one.png"], ["one.png"])
        self.tree.producer("b/two.py", ["audio/two.png"], ["two.png"])
        code, out, _ = self.tree.run("build", "--area", "math")
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(producer.find(self.tree.root)), ["launcher/a/one.py", "launcher/b/two.py"])
        self.assertEqual([path.name for path in self.tree.images.iterdir()], ["math"])
        self.assertEqual([path.name for path in (self.tree.images / "math").iterdir()], ["one.png"])

    def test_which_names_the_producer_of_a_globbed_image(self):
        self.tree.producer("a/one.py", ["fig/two-*.png"], ["two-x.png"])
        code, out, _ = self.tree.run("which", "docs/images/fig/two-x.png", "fig/none.png")
        self.assertEqual(code, 1)
        self.assertIn("fig/two-x.png: launcher/a/one.py (area fig, needs host)", out)
        self.assertIn("fig/none.png: no producer declares it", out)

    def test_list_of_a_tree_without_producers_is_empty(self):
        self.assertEqual(self.tree.run("list", "--outputs"), (0, "", ""))

    def test_list_outputs_expands_globs_against_the_committed_images(self):
        self.tree.producer("a/one.py", ["fig/one.png", "fig/two-*.png"], ["one.png"])
        self.tree.commit("fig/two-x.png", "red")
        self.tree.commit("other/x.png", "red")
        code, out, _ = self.tree.run("list", "--outputs")
        self.assertEqual((code, out.split()), (0, ["fig/one.png", "fig/two-x.png"]))

    def test_list_beyond_leaves_out_the_producers_those_needs_cover(self):
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"], needs=("host", "bakes"))
        self.tree.producer("b/two.py", ["fig/two.png"], ["two.png"], needs=("host", "gpu"))
        self.assertEqual(self.tree.run("list", "--outputs", "--beyond", "host,bakes"), (0, "fig/two.png\n", ""))
        self.assertEqual(self.tree.run("list", "--beyond", "laser")[0], 2)

    def test_needs_selects_the_producers_one_machine_can_run(self):
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"])
        self.tree.producer("b/two.py", ["fig/two.png"], ["two.png"], needs=("host", "gpu"))
        code, out, err = self.tree.run("build", "--needs", "host,bakes")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.tree.figures(), ["one.png"])
        self.assertEqual(self.tree.run("build", "--needs", "laser")[0], 2)

    def test_each_glob_runs_once_per_matching_file(self):
        self.tree.each_csv("x", "y", image="{item}-error.png")
        code, out, err = self.tree.run("build")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.tree.figures(), ["x-error.png", "y-error.png"])
        self.assertIn("fig/x-error.png: launcher/a/one.py", self.tree.run("which", "fig/x-error.png")[1])

    def test_an_each_that_names_nothing_stops_everything_before_any_run(self):
        self.tree.each_csv()
        code, _, err = self.tree.run("build")
        self.assertEqual(code, 2)
        self.assertIn("launcher/a/one.py: each glob:data/*.csv names nothing", err)
        self.assertFalse((self.tree.root / "work").exists())

    def test_each_bakes_runs_once_per_bake_and_a_missing_bake_stops_everything(self):
        from bake import bake
        found = drawn("hall.fit.bundle", "yard.fit.bundle", "hall.bundle")
        self.tree.each_bake()
        with baking(found) as fetched:
            code, _, err = self.tree.run("build")
            self.assertEqual(code, 0, err)
            self.assertEqual(fetched.call_args[0][0], found[:2])
            fetched.side_effect = bake.BakeMissing("yard.fit.bundle: not on the release")
            code, _, err = self.tree.run("build")
        self.assertEqual(self.tree.figures(), ["hall.fit.png", "yard.fit.png"])
        self.assertEqual(code, 2)
        self.assertIn("yard.fit.bundle: not on the release", err)

    def test_gpu_and_board_producers_run_one_at_a_time(self):
        for name in ("a/one.py", "b/two.py", "c/three.py"):
            self.tree.producer(name, [f"fig/{pathlib.Path(name).stem}.png"], [f"{pathlib.Path(name).stem}.png"],
                               needs=("host", "gpu" if name != "c/three.py" else "board"), prologue=ALONE)
        code, _, err = self.tree.run("build", "--jobs", "4")
        self.assertEqual(code, 0, err)

    def probed(self):
        """A built run of one producer that reads a csv and whose probe compiled data/probe.c."""
        self.tree.write("data/table.csv", "1")
        self.tree.write("data/probe.c", "int a;")
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"], extra=', reads=("data/*.csv",)', prologue=PROBE)
        self.assertEqual(self.tree.run("build")[0], 0)

    def edit_script(self, name):
        script = self.tree.root / name
        script.write_text(script.read_text() + chr(10) + "VALUE = 1" + chr(10))

    def changed(self):
        """The lines `build --changed` prints."""
        code, out, err = self.tree.run("build", "--changed")
        self.assertEqual(code, 0, err)
        return out.splitlines()

    def test_changed_skips_a_run_whose_inputs_are_unchanged_after_a_first_build_with_a_probe(self):
        self.probed()
        self.assertIn("unchanged launcher/a/one.py", self.changed())

    def test_changed_reruns_when_a_file_the_probe_compiled_changes(self):
        self.probed()
        self.tree.write("data/probe.c", "int b;")
        self.assertNotIn("unchanged launcher/a/one.py", self.changed())

    def test_changed_reruns_when_a_reads_file_changes(self):
        self.probed()
        self.tree.write("data/table.csv", "2")
        self.assertNotIn("unchanged launcher/a/one.py", self.changed())

    def test_changed_reruns_when_the_producer_code_changes(self):
        self.probed()
        self.edit_script("launcher/a/one.py")
        self.assertNotIn("unchanged launcher/a/one.py", self.changed())

    def test_changed_reruns_when_a_file_a_reads_glob_matches_is_added_or_removed(self):
        self.probed()
        self.tree.write("data/z-more.csv", "1")
        self.assertNotIn("unchanged launcher/a/one.py", self.changed())
        self.assertIn("unchanged launcher/a/one.py", self.changed())
        (self.tree.root / "data/z-more.csv").unlink()
        self.assertNotIn("unchanged launcher/a/one.py", self.changed())

    def test_changed_reruns_when_the_run_arguments_change(self):
        self.probed()
        real = producer.find

        def more_arguments(root):
            return {name: item._replace(producer=item.producer._replace(run=(*item.producer.run, "one.png")))
                    for name, item in real(root).items()}
        with mock.patch.object(producer, "find", more_arguments):
            self.assertNotIn("unchanged launcher/a/one.py", self.changed())

    def test_an_unreadable_record_runs_everything_and_is_rewritten_whole(self):
        self.probed()
        self.tree.root.joinpath("fingerprints.json").write_text('{"launcher/a/one.py": {"fing')
        code, out, err = self.tree.run("build", "--changed")
        self.assertEqual(code, 0, err)
        self.assertIn("unreadable record", err)
        self.assertNotIn("unchanged launcher/a/one.py", out.splitlines())
        self.assertIn("unchanged launcher/a/one.py", self.changed())

    def test_a_skipped_run_keeps_its_record(self):
        self.probed()
        self.assertIn("unchanged launcher/a/one.py", self.changed())
        self.assertIn("unchanged launcher/a/one.py", self.changed())

    def test_after_a_partial_run_the_untouched_runs_are_still_skipped(self):
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"])
        self.tree.producer("b/two.py", ["fig/two.png"], ["two.png"])
        self.assertEqual(self.tree.run("build")[0], 0)
        self.edit_script("launcher/a/one.py")
        self.assertEqual(self.changed(), ["unchanged launcher/b/two.py", "wrote 1 images to " + str(self.tree.images)])
        self.assertEqual(self.changed()[:2], ["unchanged launcher/a/one.py", "unchanged launcher/b/two.py"])

    def test_a_new_item_of_an_each_glob_runs_while_its_siblings_are_skipped(self):
        self.tree.each_csv("x", "y")
        self.assertEqual(self.tree.run("build")[0], 0)
        self.tree.write("data/z.csv", "3")
        lines = self.changed()
        self.assertEqual(lines, ["unchanged launcher/a/one.py[x]", "unchanged launcher/a/one.py[y]",
                                 "wrote 1 images to " + str(self.tree.images)])
        self.assertEqual(self.tree.figures(), ["x.png", "y.png", "z.png"])

    def test_changed_reruns_when_its_committed_image_is_edited_or_removed(self):
        self.probed()
        self.tree.commit("fig/one.png", "blue")
        self.assertNotIn("unchanged launcher/a/one.py", self.changed())
        (self.tree.images / "fig/one.png").unlink()
        self.assertNotIn("unchanged launcher/a/one.py", self.changed())
        self.assertEqual(self.tree.figures(), ["one.png"])

    def test_changed_reruns_when_the_toolchain_changes(self):
        with mock.patch.object(figures_runner, "toolchain", return_value={"cc": "gcc 13.2"}):
            self.probed()
            self.assertIn("unchanged launcher/a/one.py", self.changed())
        with mock.patch.object(figures_runner, "toolchain", return_value={"cc": "gcc 14.1"}):
            self.assertNotIn("unchanged launcher/a/one.py", self.changed())

    def test_changed_reruns_when_an_installed_package_the_code_pins_changes(self):
        self.tree.write("launcher/a/requirements.txt", "numpy==2.0" + chr(10))
        with mock.patch.object(figures_runner, "installed", return_value="2.0"):
            self.probed()
            self.assertIn("unchanged launcher/a/one.py", self.changed())
        with mock.patch.object(figures_runner, "installed", return_value="2.1"):
            self.assertNotIn("unchanged launcher/a/one.py", self.changed())

    def test_python_a_build_listed_counts_with_its_imports(self):
        # As build_pack.py lists itself under render_scene.sh: the runner follows what that script imports.
        self.tree.write("tools/pack.py", "import helper" + chr(10))
        self.tree.write("tools/helper.py", "VALUE = 1" + chr(10))
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"], prologue=BUILT)
        self.assertEqual(self.tree.run("build")[0], 0)
        self.assertIn("unchanged launcher/a/one.py", self.changed())
        self.tree.write("tools/helper.py", "VALUE = 2" + chr(10))
        self.assertNotIn("unchanged launcher/a/one.py", self.changed())

    def test_a_run_needing_bakes_without_an_each_reruns_when_any_lock_row_changes(self):
        lock = {"k1": {"sha256": "a"}}
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"], needs=("host", "bakes"))
        self.enterContext(baking(drawn("hall.fit.bundle"), lock))
        self.assertEqual(self.tree.run("build")[0], 0)
        self.assertIn("unchanged launcher/a/one.py", self.changed())
        lock["k1"] = {"sha256": "b"}
        self.assertNotIn("unchanged launcher/a/one.py", self.changed())

    def test_check_records_only_runs_whose_images_were_same(self):
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"])
        self.tree.commit("fig/one.png", "blue")
        self.assertEqual(self.tree.run("check", "--changed")[0], 1)
        self.assertEqual(self.tree.run("check", "--changed")[0], 1)
        self.tree.commit("fig/one.png", "red")
        self.assertEqual(self.tree.run("check", "--changed")[0], 0)
        self.assertIn("unchanged launcher/a/one.py", self.tree.run("check", "--changed")[1])

    def test_an_image_whose_item_is_gone_is_an_orphan_while_the_rest_are_unchanged(self):
        self.tree.each_csv("x", "y")
        self.assertEqual(self.tree.run("build")[0], 0)
        (self.tree.root / "data/y.csv").unlink()
        code, out, _ = self.tree.run("check", "--changed")
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines(), ["unchanged launcher/a/one.py[x]",
                                            "orphan fig/y.png: launcher/a/one.py no longer makes it"])

    def test_check_with_one_same_and_one_changed_image_of_a_run_records_nothing(self):
        self.tree.producer("a/one.py", ["fig/*.png"], ["same.png", "changed.png"])
        self.tree.commit("fig/same.png", "red")
        self.tree.commit("fig/changed.png", "blue")
        self.assertEqual(self.tree.run("check", "--changed")[0], 1)
        code, out, _ = self.tree.run("check", "--changed")
        self.assertEqual(code, 1)
        self.assertNotIn("unchanged launcher/a/one.py", out.splitlines())

    def test_check_records_the_same_item_of_an_each_and_not_the_changed_one(self):
        self.tree.each_csv("x", "y")
        self.tree.commit("fig/x.png", "red")
        self.tree.commit("fig/y.png", "blue")
        self.assertEqual(self.tree.run("check", "--changed")[0], 1)
        lines = self.tree.run("check", "--changed")[1].splitlines()
        self.assertIn("unchanged launcher/a/one.py[x]", lines)
        self.assertNotIn("unchanged launcher/a/one.py[y]", lines)

    def test_an_image_of_a_removed_item_is_an_orphan_when_every_run_is_skipped(self):
        self.tree.each_csv("x", "y")
        self.assertEqual(self.tree.run("build")[0], 0)
        (self.tree.root / "data/y.csv").unlink()
        self.assertEqual(self.tree.run("check", "--changed")[0], 1)
        # Only x is left and it is skipped: no run is made, and y's image is still reported.
        self.assertIn("orphan fig/y.png: launcher/a/one.py no longer makes it", self.tree.run("check", "--changed")[1])

    def test_a_skipped_items_declared_image_is_no_orphan(self):
        self.tree.each_csv("x", "y")
        self.assertEqual(self.tree.run("build")[0], 0)
        code, out, _ = self.tree.run("check", "--changed")
        self.assertEqual((code, out.splitlines()), (0, ["unchanged launcher/a/one.py[x]", "unchanged launcher/a/one.py[y]"]))

    def baked(self, lock):
        """Two bakes drawn by an each="bakes:" producer, built once under `lock` ({key: row}, changed by the test)."""
        self.tree.each_bake()
        self.enterContext(baking(drawn("hall.fit.bundle", "yard.fit.bundle"), lock))
        self.assertEqual(self.tree.run("build")[0], 0)

    def test_changing_one_bakes_lock_row_reruns_only_that_item(self):
        lock = {"k1": {"sha256": "a"}, "k2": {"sha256": "b"}}
        self.baked(lock)
        lock["k1"] = {"sha256": "c"}
        lines = self.tree.run("build", "--changed")[1].splitlines()
        self.assertIn("unchanged launcher/a/one.py[yard.fit]", lines)
        self.assertNotIn("unchanged launcher/a/one.py[hall.fit]", lines)

    def test_a_bake_that_becomes_locked_reruns(self):
        lock = {"k2": {"sha256": "b"}}
        self.baked(lock)
        lock["k1"] = {"sha256": "a"}
        lines = self.tree.run("build", "--changed")[1].splitlines()
        self.assertIn("unchanged launcher/a/one.py[yard.fit]", lines)
        self.assertNotIn("unchanged launcher/a/one.py[hall.fit]", lines)

    def test_a_failed_bake_fetch_and_a_missing_reads_file_are_both_reported_and_nothing_runs(self):
        from bake import bake
        self.tree.each_bake(', reads=("data/*.csv",)')
        with baking(drawn("hall.fit.bundle"), side_effect=bake.BakeMissing("hall.fit.bundle: not on the release")):
            code, _, err = self.tree.run("build")
        self.assertEqual(code, 2)
        self.assertIn("hall.fit.bundle: not on the release", err)
        self.assertIn("reads data/*.csv, which matches no file", err)
        self.assertFalse((self.tree.root / "work").exists())

    def test_no_bake_is_fetched_when_no_run_draws_one(self):
        from bake import bake
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"])
        with mock.patch.object(bake, "fetch_all") as fetched:
            self.assertEqual(self.tree.run("build")[0], 0)
        fetched.assert_not_called()

    def test_needs_includes_a_producer_only_when_all_its_needs_are_given(self):
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"], needs=("host", "bakes"))
        self.tree.producer("b/two.py", ["fig/two.png"], ["two.png"])
        self.assertEqual(self.tree.run("build", "--needs", "host")[0], 0)
        self.assertEqual(self.tree.figures(), ["two.png"])
        self.assertEqual(self.tree.run("build", "--needs", "host,bakes")[0], 0)
        self.assertEqual(self.tree.figures(), ["one.png", "two.png"])

    def test_two_glob_files_of_one_stem_stop_everything(self):
        self.tree.write("data/a/x.csv", "1")
        self.tree.write("data/b/x.csv", "2")
        self.tree.producer("a/one.py", ["fig/{item}.png"], ["{item}.png"], extra=', each="glob:data/*/x.csv"')
        code, _, err = self.tree.run("build")
        self.assertEqual(code, 2)
        self.assertIn("launcher/a/one.py: each glob:data/*/x.csv names item x twice", err)
        self.assertFalse((self.tree.root / "work").exists())

    def rendezvous(self, other, seconds):
        """A prologue that marks itself, waits up to `seconds` for `other`'s mark, and when it sees it says so
        and keeps its mark until the other has seen it too. A run that never sees another met nobody."""
        return f"""
me = pathlib.Path(__file__).stem
marks = pathlib.Path(__file__).parents[2] / "marks"
marks.mkdir(exist_ok=True)
(marks / me).touch()
deadline = time.monotonic() + {seconds}
while not (marks / {other!r}).exists() and time.monotonic() < deadline:
    time.sleep(0.01)
if (marks / {other!r}).exists():
    (marks / (me + "-met")).touch()
    while not (marks / ({other!r} + "-met")).exists() and time.monotonic() < deadline:
        time.sleep(0.01)
(marks / me).unlink()
"""

    def met(self):
        marks = self.tree.root / "marks"
        return sorted(path.name for path in marks.glob("*-met")) if marks.exists() else []

    def test_gpu_and_board_runs_never_overlap(self):
        self.tree.producer("a/gpu.py", ["fig/gpu.png"], ["gpu.png"], needs=("gpu",), prologue=self.rendezvous("board", 0.5))
        self.tree.producer("b/board.py", ["fig/board.png"], ["board.png"], needs=("board",),
                           prologue=self.rendezvous("gpu", 0.5))
        code, _, err = self.tree.run("build", "--jobs", "4")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.met(), [])

    def test_a_host_run_overlaps_a_gpu_run(self):
        self.tree.producer("a/gpu.py", ["fig/gpu.png"], ["gpu.png"], needs=("gpu",), prologue=self.rendezvous("host", 5))
        self.tree.producer("b/host.py", ["fig/host.png"], ["host.png"], prologue=self.rendezvous("gpu", 5))
        code, _, err = self.tree.run("build", "--jobs", "2")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.met(), ["gpu-met", "host-met"])


class RecordTests(TreeTest):
    """What a record vouches for: docs/images/ holds what the run's inputs make, orphans included."""

    def test_an_orphan_keeps_the_run_that_claims_it_unrecorded(self):
        self.tree.producer("a/one.py", ["fig/*.png"], ["a.png"])
        self.tree.commit("fig/a.png", "red")
        self.tree.commit("fig/gone.png", "red")
        for _ in range(2):
            code, out, _ = self.tree.run("check", "--changed")
            self.assertEqual(code, 1, out)
            self.assertIn("orphan fig/gone.png: launcher/a/one.py no longer makes it", out.splitlines())

    def test_a_build_into_another_folder_records_only_runs_whose_images_are_the_committed_ones(self):
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"])
        self.tree.producer("b/two.py", ["fig/two.png"], ["two.png"])
        self.tree.commit("fig/one.png", "blue")
        self.tree.commit("fig/two.png", "red")
        self.assertEqual(self.tree.run("build", "--into", str(self.tree.root / "elsewhere"))[0], 0)
        code, out, _ = self.tree.run("check", "--changed")
        self.assertEqual(code, 1, out)
        self.assertNotIn("unchanged launcher/a/one.py", out.splitlines())
        self.assertIn("unchanged launcher/b/two.py", out.splitlines())

    def test_a_skipped_run_built_into_another_folder_leaves_the_committed_images_there(self):
        self.tree.producer("a/one.py", ["fig/*.png"], ["one.png", "two.png"])
        self.assertEqual(self.tree.run("build")[0], 0)
        elsewhere = self.tree.root / "elsewhere"
        code, out, _ = self.tree.run("build", "--changed", "--into", str(elsewhere))
        self.assertEqual((code, out.splitlines()[0]), (0, "unchanged launcher/a/one.py"))
        self.assertEqual(sorted(path.name for path in (elsewhere / "fig").iterdir()), ["one.png", "two.png"])
        self.assertEqual((elsewhere / "fig/one.png").read_bytes(), (self.tree.images / "fig/one.png").read_bytes())

    def test_items_that_read_alike_once_cleaned_run_in_their_own_folders(self):
        self.tree.each_csv("a+b", "a b")
        code, _, err = self.tree.run("build", "--jobs", "2")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.tree.figures(), ["a b.png", "a+b.png"])

    def test_a_run_given_cc_that_lists_no_compiled_c_fails(self):
        # The fixture writes each argument after --out as an image, so the compiler {cc} names is the image.
        self.tree.producer("a/one.py", ["fig/one.png"], ["{cc}"])
        with mock.patch.object(figures_runner, "host_cc", return_value="one.png"):
            code, _, err = self.tree.run("build")
        self.assertEqual(code, 2)
        self.assertIn("launcher/a/one.py compiled C the runner could not see", err)

    def test_a_run_given_a_shell_script_that_lists_nothing_it_read_fails(self):
        self.tree.write("launcher/render.sh", "")
        real = producer.find

        def shell_run(root):
            return {name: item._replace(producer=item.producer._replace(run=("launcher/render.sh", *item.producer.run)))
                    for name, item in real(root).items()}
        # The fixture writes each argument after --out as an image, so the script goes first and is dropped.
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"], prologue='sys.argv.remove("launcher/render.sh")')
        with mock.patch.object(producer, "find", shell_run):
            code, _, err = self.tree.run("build")
        self.assertEqual(code, 2)
        self.assertIn("launcher/a/one.py compiled C the runner could not see", err)

    def test_the_renderer_build_reads_the_depends_folder_by_the_name_the_runner_sets(self):
        script = (pathlib.Path(figures_runner.ROOT) / "launcher/tools/render/render_scene.sh").read_text()
        self.assertIn(f"${{{producer.DEPENDS_FOLDER}:-}}", script)

    def test_a_docs_file_the_code_names_is_an_input(self):
        self.tree.write("docs/math/order.txt", "a b")
        self.tree.producer("a/one.py", ["fig/one.png"], ["one.png"], prologue='ORDER = "docs/math/order.txt"')
        self.assertEqual(self.tree.run("build")[0], 0)
        self.tree.write("docs/math/order.txt", "b a")
        out = self.tree.run("build", "--changed")[1]
        self.assertNotIn("unchanged launcher/a/one.py", out.splitlines())


class DeclaredProducerTests(unittest.TestCase):
    def test_the_code_of_every_declared_producer_can_be_keyed(self):
        # --changed keys each run by its import closure; a producer whose imports the walk cannot place
        # stops every build, so a new one fails here rather than in the Doc Images job.
        from docs.inputs import code_inputs
        for name, found in producer.find().items():
            with self.subTest(producer=name):
                self.assertTrue(code_inputs([found.script]))


if __name__ == "__main__":
    unittest.main()
