from app.discovery.categories.schema import (
    AttrType, AttributeSpec as A, CategorySpec, Method, Preference as P, Quality, RankingProfile,
    ReviewTheme, Role, UseCase,
)

FOOTWEAR = CategorySpec(
    key="footwear",
    label="Footwear",
    version=1,
    abstract=True,
    synonyms=("footwear", "shoes", "shoe"),
    attributes=(
        A("size_uk", "Size (UK)", AttrType.NUMBER, dimension="count",
          aliases=("size", "uk size", "shoe size"), hard_filterable=True, role=Role.VARIANT, min_verified=Method.STRUCTURED,
          minimum=1, maximum=15),
        A("upper_material", "Upper material", AttrType.MULTI_ENUM, values=("mesh", "knit", "leather", "synthetic", "suede", "canvas"),
          synonyms={"mesh": ("mesh", "engineered mesh"), "knit": ("knit", "flyknit", "primeknit"), "leather": ("leather",),
                    "synthetic": ("synthetic", "pu"), "suede": ("suede",), "canvas": ("canvas",)},
          aliases=("upper material", "upper", "outer material"), hard_filterable=True, ranking=True),
        A("sole_material", "Sole material", AttrType.MULTI_ENUM, values=("rubber", "eva", "tpu", "phylon", "pu"),
          synonyms={"rubber": ("rubber",), "eva": ("eva",), "tpu": ("tpu",), "phylon": ("phylon",), "pu": ("polyurethane",)},
          aliases=("sole material", "outsole", "sole", "midsole"), ranking=True),
        A("colour", "Colour", AttrType.ENUM,
          values=("black", "white", "grey", "navy", "blue", "red", "green", "beige", "brown", "pink", "multi"),
          synonyms={"grey": ("grey", "gray")}, aliases=("colour", "color"), hard_filterable=True, role=Role.VARIANT),
        A("weight_g", "Weight", AttrType.NUMBER, dimension="mass", aliases=("weight", "shoe weight"),
          ranking=True, higher_is_better=False, minimum=100, maximum=2000),
        A("water_resistant", "Water resistant", AttrType.BOOLEAN, aliases=("water resistant", "waterproof", "water resistance"),
          hard_filterable=True, ranking=True),
    ),
    review_themes=(
        ReviewTheme("comfort", "Comfort", ("comfortable", "very comfy", "comfy", "cushy", "no pain"), ("uncomfortable", "hurts", "painful", "blisters")),
        ReviewTheme("sole_durability", "Sole durability", ("sole is durable", "still going strong", "good grip"),
                    ("sole wore out", "sole came off", "sole peeling", "worn out quickly", "lost grip")),
        ReviewTheme("fit", "Fit", ("true to size", "fits well", "perfect fit"), ("runs small", "runs large", "too narrow", "too tight")),
    ),
    qualities=(
        Quality("comfort", ("comfortable", "comfy", "cushioned"), review_themes=("comfort",)),
        Quality("durability", ("durable", "long lasting", "long-lasting"), review_themes=("sole_durability",)),
    ),
    ranking=RankingProfile(relevance=1.0, preferences=1.2, evidence=0.9, value=0.6, freshness=0.1, missing_penalty=0.3),
)
# size_uk is read from structured variant options only (min_verified=STRUCTURED).

RUNNING_SHOES = CategorySpec(
    key="footwear.athletic.running_shoes",
    label="Running shoes",
    version=1,
    parent="footwear",
    synonyms=("running shoes", "running shoe", "runners", "running sneakers", "jogging shoes", "running trainers", "marathon shoes", "racing shoes"),
    exclude=("running shorts", "running socks"),
    search_terms=("running shoes",),
    attributes=(
        A("terrain", "Terrain", AttrType.ENUM, values=("road", "trail", "track", "treadmill"),
          synonyms={"road": ("road", "road running", "pavement", "daily road"), "trail": ("trail", "off-road"), "track": ("track", "spikes"),
                    "treadmill": ("treadmill",)},
          aliases=("terrain", "surface", "ideal for"), hard_filterable=True, ranking=True),
        A("cushioning", "Cushioning", AttrType.ENUM, values=("minimal", "moderate", "high", "max"),
          synonyms={"minimal": ("minimal cushioning", "barefoot", "minimalist"), "moderate": ("moderate cushioning", "balanced cushioning"),
                    "high": ("high cushioning", "plush", "highly cushioned", "cushioned"), "max": ("max cushioning", "maximum cushioning", "maximalist")},
          aliases=("cushioning", "cushion"), ranking=True),
        A("drop_mm", "Heel-to-toe drop", AttrType.NUMBER, dimension="length", aliases=("drop", "heel drop", "heel-to-toe drop", "offset"),
          ranking=True, minimum=0, maximum=16),
        A("support", "Support", AttrType.ENUM, values=("neutral", "stability", "motion_control"),
          synonyms={"neutral": ("neutral",), "stability": ("stability", "overpronation"), "motion_control": ("motion control",)},
          aliases=("support", "arch support", "pronation"), hard_filterable=True, ranking=True),
    ),
    use_cases=(
        UseCase("daily_road", ("daily running", "daily road running", "daily trainer", "everyday running", "daily runs"),
                (P("terrain", "eq", "road", 1.0), P("cushioning", "in", ["moderate", "high", "max"], 0.7))),
        UseCase("long_distance", ("marathon", "long distance", "long runs"), (P("cushioning", "in", ["high", "max"], 1.0),)),
        UseCase("trail", ("trail running", "hiking", "off road"), (P("terrain", "eq", "trail", 1.0),)),
        UseCase("race", ("race", "racing", "speed", "tempo"), (P("weight_g", "lte", 250, 0.8),)),
    ),
    review_themes=(
        ReviewTheme("cushioning_wear", "Cushioning degradation", ("cushioning holds up", "still bouncy"),
                    ("cushioning went flat", "lost cushioning", "flattened", "foam compressed")),
    ),
    qualities=(
        Quality("comfort", ("comfortable", "comfy", "cushioned"), review_themes=("comfort", "cushioning_wear"),
                attribute_signals=(P("cushioning", "in", ["high", "max"], 0.5),)),
    ),
    comparison=("terrain", "cushioning", "support", "drop_mm", "weight_g", "upper_material", "sole_material", "water_resistant", "colour", "size_uk"),
)

CATEGORIES = [FOOTWEAR, RUNNING_SHOES]
