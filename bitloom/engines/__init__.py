"""What an engine is, and how one is found.

An engine knows one kind of problem. It writes many Rust versions of the same function
and suggests changes to them. It never decides whether a version is correct or fast.
judge.py does that, in the same way for every engine.

To write a new engine, put a class named Engine in a Python file, based on the class
below, and give the file's path as "engine" in the job.
"""

from importlib import import_module
from importlib.util import module_from_spec, spec_from_file_location

BUILT_IN = ("patterns", "bytes")

# The CPU features each level needs, and how many bytes one vector holds.
FEATURES = {"avx2": "avx2,popcnt,bmi1,bmi2", "avx512": "avx2,avx512f,avx512bw,popcnt,bmi1,bmi2"}
WIDTH = {"avx2": 32, "avx512": 64}


class JobError(ValueError):
    """The job is incomplete, unsupported, or contradicts its examples or original code."""


def has_features(level):
    """A Rust condition that is true when the running CPU has a level's instructions."""
    return " && ".join(f'is_x86_feature_detected!("{f}")' for f in FEATURES[level].split(","))


class Engine:
    """Base for all engines. A recipe is a plain dict describing one version."""

    crates = {}            # Rust packages the generated code may use, as {name: version}
    entries = ["judged"]   # functions in each version to check; only the first is timed

    def __init__(self, settings, folder, levels):
        """settings comes from the job. folder is where the job file is. levels lists the
        vector instruction sets to use, any of avx2 and avx512. Raise JobError if the
        settings do not fit this engine. Add every extra file read to self.files."""
        self.settings, self.folder, self.levels, self.files = settings, folder, levels, []

    def example(self, example):
        """Turn an example from the job into (input bytes, the Answer as Rust {:?} text)."""
        raise JobError("this engine does not support examples, so give the original code")

    def common(self):
        """Rust shared by all versions. Must define two things:
        pub type or struct Answer, with Default, PartialEq and Debug;
        pub fn plain(input: &[u8], answer: &mut Answer), the obvious slow way.
        Every function given an Answer must overwrite whatever it held before."""
        raise NotImplementedError

    def ordinary(self):
        """Recipes for what a good programmer would normally write. These must be beaten."""
        raise NotImplementedError

    def starts(self, sample):
        """Recipes to begin the search with. sample is typical input."""
        raise NotImplementedError

    def mutate(self, recipe, rng):
        """Return a changed copy of a recipe. Do not alter the one given."""
        raise NotImplementedError

    def version(self, recipe):
        """Rust for one version. Must define every function named in `entries`, each as
        pub fn name(input: &[u8], answer: &mut Answer). common() is already imported."""
        raise NotImplementedError

    def describe(self, recipe):
        """A few words naming a recipe, for the report."""
        return " ".join(f"{k}={v}" for k, v in recipe.items())

    def awkward(self, sample, rng):
        """Extra inputs likely to break versions. The judge also makes its own."""
        return []

    def module(self, recipe, notes):
        """The finished Rust file for the application."""
        return "\n".join([*(f"// {line}" for line in notes), "#![allow(dead_code, unused_parens, unused_unsafe)]", "",
                          self.common(), "", self.version(recipe), ""])


def find(name, folder):
    """Load a built-in engine by name, or an engine file that sits beside the job."""
    if name in BUILT_IN:
        return import_module(f"{__name__}.{name}").Engine, None
    path = folder / name
    if path.suffix != ".py" or not path.is_file():
        raise JobError(f"engine must be one of {list(BUILT_IN)} or a .py file beside the job")
    spec = spec_from_file_location("custom_engine", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    if not issubclass(getattr(module, "Engine", object), Engine):
        raise JobError(f"{name} must contain a class Engine based on bitloom.engines.Engine")
    return module.Engine, path
