"""The finished stages of a mesh bake, kept until its file is made, so that a bake that died goes on at the step it died in.

A stage is kept under a key of everything it is made from: the bake's recipe and the code that stage reaches
(`bake.mesh_stage_key`). A fix in a later step therefore leaves the earlier stages valid."""

import pickle
import shutil
import time

# A stage made faster than this is made again rather than kept, and its key, which takes a few seconds, never asked for.
KEEP_AFTER_S = 5.0


class NoStages:
    """Makes every stage and keeps none."""

    def kept(self, stage, make, part=""):
        return make()


NO_STAGES = NoStages()


class Stages:
    """Keeps stages in `folder`, one file each; `key_of(stage)` names what the stage is made from."""

    def __init__(self, folder, key_of, keep_after=None):
        self.folder, self.key_of = folder, key_of
        self.keep_after = KEEP_AFTER_S if keep_after is None else keep_after

    def path(self, stage, part):
        return self.folder / f"{stage}{part}-{self.key_of(stage)}.pickle"

    def kept(self, stage, make, part=""):
        """`make()`, or what an earlier run made for the same key. `part` tells apart several results of one stage."""
        if self.folder.is_dir() and (path := self.path(stage, part)).is_file():
            with open(path, "rb") as file:
                value = pickle.load(file)
            print(f"bake stage {stage}{part}: taken from the run that stopped", flush=True)
            return value
        start = time.monotonic()
        value = make()
        if time.monotonic() - start >= self.keep_after:
            self.folder.mkdir(parents=True, exist_ok=True)
            path = self.path(stage, part)
            partial = path.with_suffix(".partial")
            with open(partial, "wb") as file:
                pickle.dump(value, file, pickle.HIGHEST_PROTOCOL)
            partial.replace(path)
        return value

    def clear(self):
        shutil.rmtree(self.folder, ignore_errors=True)