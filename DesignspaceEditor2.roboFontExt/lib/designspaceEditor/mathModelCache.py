"""Model-aware memoize cache for ufoProcessor.

ufoProcessor memoizes getGlyphMutator and friends with a key built from the
call's arguments. The math model (operator.useVarlib) is operator state, not an
argument, so flipping it -- the Generate sheet, or the UseVarLib context manager
the Preview window uses to force MutatorMath -- can serve a mutator that was
built with the other model, while the ufoProcessor.mathmodel lib key reports
the model that was asked for.

installMathModelAwareCache() re-wraps those methods so the model is part of the
cache key. Each model gets its own entries, nothing is cleared, and
UFOOperator.changed() / glyphChanged() keep working because the key stays
(functionName, data) with data["self"] and data["glyphName"] intact.
Idempotent: safe to call on every import or extension reload.
"""
import functools
import inspect

from ufoProcessor import ufoOperator

MEMOIZED_METHODS = (
    "getInfoMutator",
    "getLibEntryMutator",
    "getKerningMutator",
    "getGlyphMutator",
    "collectSourcesForGlyph",
    "makeOneGlyph",
)


def _modelAwareMemoize(function):
    argsKeys = [p.name for p in inspect.signature(function).parameters.values()]

    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        boundArgs = dict(**{k: v for k, v in zip(argsKeys, args)}, **kwargs)
        if "self" in boundArgs:
            boundArgs["_mathModel"] = getattr(boundArgs["self"], "useVarlib", None)
        key = (function.__name__, ufoOperator.immutify(boundArgs))
        cache, stats = ufoOperator._memoizeCache, ufoOperator._memoizeStats
        if cache is None:
            return function(*args, **kwargs)
        if key in cache:
            stats[key] += 1
            return cache[key]
        result = function(*args, **kwargs)
        cache[key] = result
        stats[key] = 1
        return result

    wrapper._mathModelAware = True
    return wrapper


def installMathModelAwareCache(cls=ufoOperator.UFOOperator):
    """Re-wrap the memoized methods of `cls`; returns the names patched."""
    patched = []
    for name in MEMOIZED_METHODS:
        method = getattr(cls, name, None)
        if method is None or getattr(method, "_mathModelAware", False):
            continue
        original = getattr(method, "__wrapped__", method)
        setattr(cls, name, _modelAwareMemoize(original))
        patched.append(name)
    return patched
