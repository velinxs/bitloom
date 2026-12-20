"""What an engine is.

An engine knows one kind of problem. It describes versions of the same function as
recipes: plain data that says which strategy to use, with no code in it. It turns a recipe
into Rust or C++, and suggests changes to recipes. It never decides whether a version is
correct or fast. judge.py does that, in the same way for every engine.

Each engine is a folder: manifest.json says what it can do, ENGINE.md how to use it, and
engine.py holds a class named Engine based on the class below. registry.py finds them.
Copy engines/_template to make a new one (`python3 -m bitloom new-engine NAME`).
"""

from importlib.util import module_from_spec, spec_from_file_location

# The CPU features each level needs, and how many bytes one vector holds.
FEATURES = {"avx2": "avx2,popcnt,bmi1,bmi2", "avx512": "avx2,avx512f,avx512bw,popcnt,bmi1,bmi2"}
WIDTH = {"avx2": 32, "avx512": 64}


class JobError(ValueError):
    """The job is incomplete, unsupported, or contradicts its examples or original code."""


def has_features(level):
    """A Rust condition that is true when the running CPU has a level's instructions."""
    return " && ".join(f'is_x86_feature_detected!("{f}")' for f in FEATURES[level].split(","))


class Engine:
    """Base for all engines. A recipe is a plain dict describing one version.

    The parts of the method list in the architecture notes map onto these methods:
    capabilities = the manifest, analyze = __init__ and starts, generate_candidates = starts,
    mutate = mutate, emit = version and emit, describe = describe,
    generate_edge_cases = awkward.
    """

    crates = {}            # Rust packages the generated code may use, as {name: version}
    entries = ["judged"]   # functions in each version to check; only the first is timed
    manifest = {"languages": ["rust"]}  # replaced by the engine's manifest.json when loaded
    language = "rust"      # the language versions are written in; set from the job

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

    def capabilities(self):
        """What this engine says it can do: its manifest."""
        return self.manifest

    def native_version(self, recipe, tag, language):
        """For engines that list c or cpp among their languages: one version in that
        language, to be judged. Returns (C or C++ source, Rust).

        The source must offer C functions (extern "C" in C++) whose names start with `tag`,
        and keep everything else out of other versions' way: static, or in a namespace.
        The Rust is put in place of version(recipe): it declares those functions and
        defines every function in `entries` by calling them.
        """
        raise JobError(f"the engine {self.manifest.get('name')} cannot write {language}")

    def native_module(self, recipe, notes, name, language):
        """For engines that list c or cpp: the finished header. In C++ everything is in
        namespace `name`; in C every name starts with `name`_."""
        raise JobError(f"the engine {self.manifest.get('name')} cannot write {language}")

    def emit(self, recipe, language, notes=(), name="bitloom"):
        """The finished file for an application, in "rust", "c" or "cpp"."""
        if language not in self.manifest["languages"]:
            raise JobError(f"the engine {self.manifest.get('name')} does not write {language}")
        if language == "rust":
            return self.module(recipe, list(notes))
        return self.native_module(recipe, list(notes), name, language)


def find(name, folder):
    """The engine a job names, as (Engine class, path of code not built in, or None).

    A name is looked up in the registry: the built-in engines, the job's own engines/
    folder, and optimized/engines/ in the current folder. A name ending in .py is an
    engine file beside the job, the older way of adding one.
    """
    if not name.endswith(".py"):
        from ..registry import default_folders, find as look_up
        kind, entry = look_up(name, [folder / "engines", *default_folders()])
        return kind, None if entry.built_in else entry.folder / "engine.py"
    path = folder / name
    if not path.is_file():
        raise JobError(f"{name} is not a file beside the job")
    spec = spec_from_file_location("custom_engine", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    if not issubclass(getattr(module, "Engine", object), Engine):
        raise JobError(f"{name} must contain a class Engine based on bitloom.engines.Engine")
    module.Engine.manifest = {"name": path.stem, "languages": ["rust"]}
    return module.Engine, path
