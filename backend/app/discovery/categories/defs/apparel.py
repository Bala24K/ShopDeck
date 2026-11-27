from app.discovery.categories.schema import (
    AttrType, AttributeSpec as A, CategorySpec, Method, Preference as P, Quality, RankingProfile,
    ReviewTheme, Role, UseCase,
)

FIBRES = ("cotton", "organic_cotton", "polyester", "elastane", "linen", "viscose", "modal", "wool", "nylon", "bamboo", "lyocell")

APPAREL = CategorySpec(
    key="apparel",
    label="Clothing",
    version=1,
    abstract=True,
    synonyms=("clothing", "clothes", "apparel", "garment"),
    attributes=(
        # "100% cotton" is a composition claim; "premium cotton" in a title is
        # only a material mention (TEXT). A composition hard filter needs a
        # composition stated in a spec table, feed field or explicit
        # "100% cotton" text, never an adjective.
        A("composition", "Fabric composition", AttrType.COMPOSITION, values=FIBRES,
          aliases=("composition", "fabric composition", "material composition", "fabric"),
          hard_filterable=True, ranking=True, min_verified=Method.TEXT),
        A("material", "Material", AttrType.MULTI_ENUM, values=FIBRES,
          synonyms={"cotton": ("cotton",), "organic_cotton": ("organic cotton",), "polyester": ("polyester", "poly"),
                    "elastane": ("elastane", "spandex", "lycra"), "linen": ("linen",), "viscose": ("viscose", "rayon"),
                    "modal": ("modal",), "wool": ("wool", "merino"), "nylon": ("nylon", "polyamide"),
                    "bamboo": ("bamboo",), "lyocell": ("lyocell", "tencel")},
          aliases=("material", "fabric"), hard_filterable=True, ranking=True),
        A("fit", "Fit", AttrType.ENUM, values=("oversized", "relaxed", "regular", "slim", "skinny", "boxy"),
          synonyms={"oversized": ("oversized", "over-sized", "oversize", "drop shoulder", "drop-shoulder"),
                    "relaxed": ("relaxed fit", "relaxed", "loose fit", "loose"), "regular": ("regular fit", "classic fit"),
                    "slim": ("slim fit", "slim"), "skinny": ("skinny",), "boxy": ("boxy",)},
          aliases=("fit", "fit type"), hard_filterable=True, ranking=True),
        A("size", "Size", AttrType.ENUM, values=("XXS", "XS", "S", "M", "L", "XL", "XXL", "3XL", "4XL"),
          synonyms={"XXS": ("xxs",), "XS": ("xs", "extra small"), "S": ("small",), "M": ("medium",), "L": ("large",),
                    "XL": ("xl", "extra large"), "XXL": ("xxl", "2xl"), "3XL": ("3xl", "xxxl"), "4XL": ("4xl",)},
          aliases=("size",), hard_filterable=True, role=Role.VARIANT, min_verified=Method.STRUCTURED),
        A("colour", "Colour", AttrType.ENUM,
          values=("black", "white", "grey", "navy", "blue", "red", "green", "olive", "beige", "brown", "pink", "purple", "yellow", "orange", "maroon", "multi"),
          synonyms={"grey": ("grey", "gray", "charcoal", "heather"), "navy": ("navy",), "beige": ("beige", "cream", "off white", "off-white", "sand"),
                    "maroon": ("maroon", "burgundy", "wine"), "olive": ("olive", "khaki")},
          aliases=("colour", "color"), hard_filterable=True, role=Role.VARIANT),
        A("pattern", "Pattern", AttrType.ENUM, values=("solid", "striped", "printed", "graphic", "checked", "tie_dye"),
          synonyms={"solid": ("solid", "plain"), "striped": ("striped", "stripes"), "printed": ("printed", "print"),
                    "graphic": ("graphic", "graphic print", "graphic printed"), "checked": ("checked", "checks", "plaid"), "tie_dye": ("tie dye", "tie-dye")},
          aliases=("pattern",), hard_filterable=True, ranking=True),
        A("gsm", "Fabric weight", AttrType.NUMBER, dimension="density", aliases=("gsm", "fabric weight", "weight (gsm)"),
          hard_filterable=True, ranking=True, higher_is_better=True, minimum=80, maximum=600),
        A("care", "Care instructions", AttrType.TEXT, aliases=("care", "care instructions", "wash care")),
        A("construction", "Construction & stitching", AttrType.TEXT,
          aliases=("construction", "stitching", "stitch"), ranking=True),
    ),
    use_cases=(
        UseCase("everyday", ("everyday", "daily wear", "casual"), (P("fit", "in", ["regular", "relaxed", "oversized"], 0.3),)),
        UseCase("summer", ("summer", "hot weather", "breathable"), (P("material", "contains", "cotton", 0.6), P("gsm", "lte", 200, 0.4))),
        UseCase("gym", ("gym", "workout", "training"), (P("material", "contains", "polyester", 0.5),)),
    ),
    review_themes=(
        ReviewTheme("fabric_quality", "Fabric quality", ("soft", "good fabric", "quality fabric", "thick", "premium feel", "breathable"),
                    ("thin", "rough", "itchy", "cheap fabric", "see through", "see-through", "pilling")),
        ReviewTheme("stitching", "Stitching", ("good stitching", "well stitched", "neat stitching", "sturdy seams"),
                    ("stitching came off", "loose threads", "seam opened", "poor stitching", "torn")),
        ReviewTheme("shrinkage", "Shrinkage", ("no shrinkage", "didn't shrink", "did not shrink"),
                    ("shrunk", "shrank", "shrinks", "shrinkage")),
        ReviewTheme("colour_fastness", "Colour fastness", ("colour stays", "no fading", "color didn't fade"),
                    ("faded", "fades", "colour bleed", "color bleed", "lost colour")),
        ReviewTheme("fit_consistency", "Fit consistency", ("true to size", "fits perfectly", "perfect fit"),
                    ("runs small", "runs large", "size too small", "size too big", "inconsistent size")),
    ),
    qualities=(
        Quality("durability", ("durable", "long lasting", "long-lasting", "lasts long", "good quality"),
                review_themes=("stitching", "shrinkage", "colour_fastness", "fabric_quality"),
                attribute_signals=(P("gsm", "gte", 180, 0.5),)),
        Quality("stitching", ("good stitching", "well stitched", "well made"), review_themes=("stitching",)),
        Quality("comfort", ("comfortable", "soft"), review_themes=("fabric_quality",)),
    ),
    ranking=RankingProfile(relevance=1.0, preferences=1.2, evidence=0.8, value=0.6, freshness=0.1, missing_penalty=0.3),
    comparison=("composition", "material", "fit", "gsm", "pattern", "colour", "size", "construction", "care"),
)

TSHIRT = CategorySpec(
    key="apparel.tops.tshirt",
    label="T-shirts",
    version=1,
    parent="apparel",
    synonyms=("t-shirt", "t shirt", "tshirt", "tee", "tees", "t-shirts", "tshirts"),
    exclude=("dress", "shirt dress"),
    search_terms=("t-shirt",),
    attributes=(
        A("neckline", "Neckline", AttrType.ENUM, values=("crew", "v_neck", "polo", "henley", "mock"),
          synonyms={"crew": ("crew neck", "round neck", "crew-neck", "crewneck"), "v_neck": ("v neck", "v-neck"),
                    "polo": ("polo", "collar"), "henley": ("henley",), "mock": ("mock neck", "turtle neck")},
          aliases=("neck", "neckline", "neck type"), hard_filterable=True, ranking=True),
        A("sleeve", "Sleeve", AttrType.ENUM, values=("short", "long", "sleeveless", "half"),
          synonyms={"short": ("short sleeve", "short-sleeve", "short sleeves"), "long": ("long sleeve", "full sleeve", "long sleeves", "full sleeves"),
                    "sleeveless": ("sleeveless", "tank"), "half": ("half sleeve", "half sleeves")},
          aliases=("sleeve", "sleeve length", "sleeve type"), hard_filterable=True, ranking=True),
    ),
    comparison=("composition", "material", "fit", "gsm", "neckline", "sleeve", "pattern", "colour", "size", "construction", "care"),
)

CATEGORIES = [APPAREL, TSHIRT]
