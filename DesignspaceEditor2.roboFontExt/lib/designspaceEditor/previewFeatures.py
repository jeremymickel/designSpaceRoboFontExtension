"""
Lightweight OpenType feature support for the Location Preview.

The preview interpolates glyphs by name, there is no compiled binary to shape
with. Instead the default source's features.fea is parsed with fontTools
feaLib and the plain substitution lookups (single, multiple, alternate and
ligature) are applied to the glyph run before interpolation. That is enough
for stylistic sets, small caps, figure styles, ligatures and the like.
Contextual and reverse chaining lookups are ignored.
"""

import io
import itertools
import os

import vanilla

from fontTools.feaLib import ast
from fontTools.feaLib.parser import Parser


# friendly names for common GSUB features
featureNames = {
    "aalt": "Access All Alternates",
    "c2sc": "Capitals to Small Caps",
    "calt": "Contextual Alternates",
    "case": "Case Sensitive Forms",
    "ccmp": "Glyph Composition",
    "clig": "Contextual Ligatures",
    "dlig": "Discretionary Ligatures",
    "dnom": "Denominators",
    "frac": "Fractions",
    "hist": "Historical Forms",
    "hlig": "Historical Ligatures",
    "liga": "Standard Ligatures",
    "lnum": "Lining Figures",
    "locl": "Localized Forms",
    "numr": "Numerators",
    "onum": "Oldstyle Figures",
    "ordn": "Ordinals",
    "pnum": "Proportional Figures",
    "rlig": "Required Ligatures",
    "salt": "Stylistic Alternates",
    "sinf": "Scientific Inferiors",
    "smcp": "Small Caps",
    "subs": "Subscript",
    "sups": "Superscript",
    "swsh": "Swash",
    "titl": "Titling",
    "tnum": "Tabular Figures",
    "unic": "Unicase",
    "zero": "Slashed Zero",
}


def _cleanLabel(text):
    # keep the ezui markup parser safe
    return "".join(c for c in text if c.isalnum() or c in " -.,'&/").strip()


def featureLabel(tag, name=None):
    if name:
        name = _cleanLabel(name)
    if name:
        return f"{tag}  {name}"
    if tag in featureNames:
        return f"{tag}  {featureNames[tag]}"
    if tag.startswith("ss") and tag[2:].isdigit():
        return f"{tag}  Stylistic Set {int(tag[2:])}"
    if tag.startswith("cv") and tag[2:].isdigit():
        return f"{tag}  Character Variant {int(tag[2:])}"
    return tag


def _glyphSet(obj):
    if hasattr(obj, "glyphSet"):
        return list(obj.glyphSet())
    return [obj]


class Lookup:

    """
    A flattened GSUB lookup: a single/multiple substitution map
    and a list of ligatures, applied in one pass over a glyph run.
    """

    def __init__(self):
        self.single = {}      # glyphName -> [glyphName, ...]
        self.ligatures = {}   # (glyphName, ...) -> glyphName

    def isEmpty(self):
        return not self.single and not self.ligatures

    def addStatement(self, statement):
        # contextual variants are skipped
        if getattr(statement, "prefix", None) or getattr(statement, "suffix", None):
            return
        if isinstance(statement, ast.SingleSubstStatement):
            originals = _glyphSet(statement.glyphs[0])
            replacements = _glyphSet(statement.replacements[0])
            if len(replacements) == 1:
                replacements = replacements * len(originals)
            for original, replacement in zip(originals, replacements):
                self.single.setdefault(original, [replacement])
        elif isinstance(statement, ast.MultipleSubstStatement):
            originals = _glyphSet(statement.glyph)
            replacements = [_glyphSet(r) for r in statement.replacement]
            for index, original in enumerate(originals):
                sequence = []
                for replacement in replacements:
                    if len(replacement) == 1:
                        sequence.append(replacement[0])
                    elif index < len(replacement):
                        sequence.append(replacement[index])
                self.single.setdefault(original, sequence)
        elif isinstance(statement, ast.AlternateSubstStatement):
            originals = _glyphSet(statement.glyph)
            alternates = _glyphSet(statement.replacement)
            if alternates:
                for original in originals:
                    # the first alternate is what most editors show
                    self.single.setdefault(original, [alternates[0]])
        elif isinstance(statement, ast.LigatureSubstStatement):
            positions = [_glyphSet(g) for g in statement.glyphs]
            for sequence in itertools.product(*positions):
                self.ligatures.setdefault(tuple(sequence), statement.replacement)

    def apply(self, glyphNames):
        if self.isEmpty():
            return glyphNames
        result = []
        maxLigatureLength = max((len(k) for k in self.ligatures), default=0)
        i = 0
        count = len(glyphNames)
        while i < count:
            matched = False
            for length in range(min(maxLigatureLength, count - i), 1, -1):
                sequence = tuple(glyphNames[i:i + length])
                if sequence in self.ligatures:
                    result.append(self.ligatures[sequence])
                    i += length
                    matched = True
                    break
            if matched:
                continue
            glyphName = glyphNames[i]
            if glyphName in self.single:
                result.extend(self.single[glyphName])
            else:
                result.append(glyphName)
            i += 1
        return result


class FeatureSubstitutions:

    """
    Parse a feature file text and collect, per feature tag,
    the lookups it uses in definition order.
    """

    def __init__(self, featureText, includeDir=None):
        self.features = {}        # tag -> [lookupIndex, ...]
        self.names = {}           # tag -> featureNames name
        self.lookups = []         # Lookup objects in definition order
        self.error = None
        self._lookupBlocks = {}   # id(LookupBlock) -> lookupIndex
        if not featureText or not featureText.strip():
            return
        try:
            # no glyphNames: sources under construction often reference
            # glyphs that do not exist yet, and that should not break the preview
            parser = Parser(io.StringIO(featureText), includeDir=includeDir)
            doc = parser.parse()
        except Exception as e:
            self.error = str(e)
            return
        for statement in doc.statements:
            if isinstance(statement, ast.LookupBlock):
                self._registerLookupBlock(statement)
            elif isinstance(statement, ast.FeatureBlock):
                self._collectFeature(statement)

    def _registerLookupBlock(self, block):
        key = id(block)
        if key in self._lookupBlocks:
            return self._lookupBlocks[key]
        lookup = Lookup()
        for statement in block.statements:
            lookup.addStatement(statement)
        index = len(self.lookups)
        self.lookups.append(lookup)
        self._lookupBlocks[key] = index
        return index

    def _collectFeature(self, block):
        tag = block.name
        indices = self.features.setdefault(tag, [])
        inline = None
        for statement in block.statements:
            if isinstance(statement, ast.LookupBlock):
                indices.append(self._registerLookupBlock(statement))
                inline = None
            elif isinstance(statement, ast.LookupReferenceStatement):
                indices.append(self._registerLookupBlock(statement.lookup))
                inline = None
            elif isinstance(statement, ast.NestedBlock):
                # featureNames { name "..."; }
                for nested in statement.statements:
                    if isinstance(nested, ast.FeatureNameStatement) and tag not in self.names:
                        self.names[tag] = nested.string
            elif isinstance(statement, (
                    ast.SingleSubstStatement,
                    ast.MultipleSubstStatement,
                    ast.AlternateSubstStatement,
                    ast.LigatureSubstStatement)):
                if inline is None:
                    inline = Lookup()
                    indices.append(len(self.lookups))
                    self.lookups.append(inline)
                inline.addStatement(statement)
        # drop features without any usable substitution
        if not any(not self.lookups[i].isEmpty() for i in indices):
            del self.features[tag]

    def tags(self):
        """
        Feature tags in display order: stylistic sets and character
        variants in numeric order first, then the other features in file order.
        """
        def numbered(prefix, tag):
            return tag.startswith(prefix) and tag[len(prefix):].isdigit()

        stylisticSets = sorted((t for t in self.features if numbered("ss", t)), key=lambda t: int(t[2:]))
        characterVariants = sorted((t for t in self.features if numbered("cv", t)), key=lambda t: int(t[2:]))
        regular = [t for t in self.features if not numbered("ss", t) and not numbered("cv", t)]
        return stylisticSets + characterVariants + regular

    def apply(self, glyphNames, enabledTags):
        indices = set()
        for tag in enabledTags:
            indices.update(self.features.get(tag, []))
        for index in sorted(indices):
            glyphNames = self.lookups[index].apply(glyphNames)
        return glyphNames


_cache = {}


def getFeatureSubstitutions(font):
    """
    Return a FeatureSubstitutions object for a defcon/fontParts font,
    cached on the feature text.
    """
    if font is None:
        return None
    try:
        text = font.features.text or ""
    except Exception:
        return None
    path = getattr(font, "path", None)
    includeDir = os.path.dirname(path) if path else None
    key = (path, text)
    if key not in _cache:
        _cache.clear()
        _cache[key] = FeatureSubstitutions(text, includeDir=includeDir)
    return _cache[key]


class PreviewFeaturesPopover:

    """
    A popover with a scrollable column of feature checkboxes.
    """

    rowHeight = 24
    maxScrollHeight = 400
    width = 300
    margin = 12

    def __init__(self, parent, substitutions, enabledTags, callback):
        self.callback = callback
        self.tags = []
        self.checkBoxes = []
        enabledTags = set(enabledTags)

        if substitutions is None or not substitutions.tags():
            message = "No substitution features found in the default source."
            if substitutions is not None and substitutions.error:
                message = "Could not parse the feature file, see the output window."
                print(f"Location Preview: could not parse features: {substitutions.error}")
            self.w = vanilla.Popover((self.width, 60), parentView=parent, preferredEdge="bottom", behavior="transient")
            self.w.message = vanilla.TextBox((self.margin, 12, -self.margin, 40), message, sizeStyle="small")
            self.w.open()
            return

        tags = substitutions.tags()
        contentHeight = len(tags) * self.rowHeight + 8
        scrollHeight = min(contentHeight, self.maxScrollHeight)
        buttonArea = 44

        self.w = vanilla.Popover((self.width, scrollHeight + buttonArea + 12), parentView=parent, preferredEdge="bottom", behavior="transient")

        # checkboxes live in a group inside a scroll view, so any number fits
        self.group = vanilla.Group((0, 0, self.width, contentHeight))
        for index, tag in enumerate(tags):
            self.tags.append(tag)
            checkBox = vanilla.CheckBox(
                (self.margin, 4 + index * self.rowHeight, -self.margin, self.rowHeight),
                featureLabel(tag, substitutions.names.get(tag)),
                value=tag in enabledTags,
                callback=self.checkBoxCallback
            )
            setattr(self.group, f"checkBox_{index}", checkBox)
            self.checkBoxes.append(checkBox)

        self.w.scroll = vanilla.ScrollView(
            (0, 8, -0, scrollHeight),
            self.group.getNSView(),
            hasHorizontalScroller=False,
            autohidesScrollers=True,
            drawsBackground=False
        )
        self.w.selectAll = vanilla.Button((self.margin, -32, 90, 22), "Select All", callback=self.selectAllCallback, sizeStyle="small")
        self.w.clear = vanilla.Button((-90 - self.margin, -32, 90, 22), "Clear", callback=self.clearCallback, sizeStyle="small")
        self.w.bind("did close", self.popoverDidClose)
        self.w.open()
        # the document view is not flipped, so start scrolled to the top
        documentView = self.group.getNSView()
        documentView.scrollPoint_((0, documentView.frame().size.height))

    def popoverDidClose(self, sender):
        # the owner keeps a reference until the next popover replaces this one
        self.callback = None

    def getEnabledTags(self):
        return [tag for tag, checkBox in zip(self.tags, self.checkBoxes) if checkBox.get()]

    def _setAll(self, value):
        for checkBox in self.checkBoxes:
            checkBox.set(value)

    def _notify(self):
        if self.callback is not None:
            self.callback(self.getEnabledTags())

    def checkBoxCallback(self, sender):
        self._notify()

    def selectAllCallback(self, sender):
        self._setAll(True)
        self._notify()

    def clearCallback(self, sender):
        self._setAll(False)
        self._notify()
