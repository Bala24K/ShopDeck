from app.discovery.categories.schema import (
    AttrType, AttributeSpec as A, CategorySpec, Method, Preference as P, Quality, RankingProfile,
    ReviewTheme, Role, UseCase,
)

FURNITURE = CategorySpec(
    key="furniture",
    label="Furniture",
    version=1,
    abstract=True,
    synonyms=("furniture",),
    attributes=(
        A("frame_material", "Frame material", AttrType.MULTI_ENUM, values=("steel", "aluminium", "wood", "plastic", "nylon"),
          synonyms={"steel": ("steel", "metal"), "aluminium": ("aluminium", "aluminum"), "wood": ("wood", "wooden", "plywood"),
                    "plastic": ("plastic", "pp"), "nylon": ("nylon",)},
          aliases=("frame material", "base material", "frame"), ranking=True),
        A("weight_capacity_g", "Weight capacity", AttrType.NUMBER, dimension="mass", aliases=("weight capacity", "max load", "load capacity"),
          hard_filterable=True, ranking=True, higher_is_better=True, minimum=20_000, maximum=400_000),
        A("assembly_required", "Assembly required", AttrType.BOOLEAN, aliases=("assembly", "assembly required", "diy")),
        A("warranty_months", "Warranty", AttrType.NUMBER, dimension="period", aliases=("warranty",), ranking=True, higher_is_better=True),
    ),
    review_themes=(
        ReviewTheme("sturdiness", "Sturdiness", ("sturdy", "solid", "stable"), ("wobbly", "broke", "unstable", "cracked")),
        ReviewTheme("assembly", "Assembly", ("easy to assemble", "easy assembly"), ("hard to assemble", "missing parts", "screws missing")),
    ),
    qualities=(Quality("durability", ("durable", "long lasting", "sturdy"), review_themes=("sturdiness",)),),
    ranking=RankingProfile(relevance=1.0, preferences=1.2, evidence=0.9, value=0.6, freshness=0.1, missing_penalty=0.3),
)

OFFICE_CHAIR = CategorySpec(
    key="furniture.seating.office_chair",
    label="Office chairs",
    version=1,
    parent="furniture",
    synonyms=("office chair", "ergonomic chair", "desk chair", "study chair", "computer chair", "gaming chair"),
    exclude=("chair mat", "chair cover", "chair wheels"),
    search_terms=("ergonomic office chair",),
    attributes=(
        A("lumbar_support", "Lumbar support", AttrType.ENUM, values=("none", "fixed", "adjustable"),
          synonyms={"fixed": ("lumbar support", "fixed lumbar"), "adjustable": ("adjustable lumbar", "adjustable lumbar support", "2d lumbar", "3d lumbar")},
          aliases=("lumbar support", "lumbar"), hard_filterable=True, ranking=True),
        A("armrests", "Armrests", AttrType.ENUM, values=("none", "fixed", "1d", "2d", "3d", "4d"),
          synonyms={"fixed": ("fixed armrest", "fixed arms"), "1d": ("1d armrest",), "2d": ("2d armrest",), "3d": ("3d armrest",), "4d": ("4d armrest", "4d armrests")},
          aliases=("armrest", "armrests", "arm rest"), ranking=True),
        A("upholstery", "Upholstery", AttrType.ENUM, values=("mesh", "fabric", "leatherette", "leather"),
          synonyms={"mesh": ("mesh",), "fabric": ("fabric",), "leatherette": ("leatherette", "pu leather", "faux leather"), "leather": ("genuine leather",)},
          aliases=("upholstery", "seat material", "back material"), hard_filterable=True, ranking=True),
        A("headrest", "Headrest", AttrType.BOOLEAN, aliases=("headrest", "head rest"), hard_filterable=True, ranking=True),
        A("recline", "Recline", AttrType.BOOLEAN, aliases=("recline", "reclining", "tilt"), ranking=True),
    ),
    use_cases=(
        UseCase("long_hours", ("long working hours", "long hours", "all day", "8 hours", "work from home", "wfh"),
                (P("lumbar_support", "eq", "adjustable", 1.0), P("upholstery", "eq", "mesh", 0.4), P("armrests", "in", ["3d", "4d"], 0.5),
                 P("headrest", "true", None, 0.3))),
        UseCase("gaming", ("gaming",), (P("recline", "true", None, 0.6), P("headrest", "true", None, 0.5))),
    ),
    review_themes=(
        ReviewTheme("back_comfort", "Back comfort", ("back pain gone", "good lumbar", "comfortable for long hours", "great back support"),
                    ("back pain", "lumbar is useless", "uncomfortable after", "hurts my back")),
        ReviewTheme("cushion_wear", "Seat cushion wear", ("cushion holds up",), ("cushion flattened", "seat sagging", "foam compressed")),
        ReviewTheme("gas_lift", "Gas lift", ("height stays",), ("sinks", "gas lift failed", "cylinder failed", "keeps going down")),
    ),
    qualities=(
        Quality("ergonomics", ("ergonomic", "good posture", "back support"), review_themes=("back_comfort",),
                attribute_signals=(P("lumbar_support", "eq", "adjustable", 0.6),)),
        Quality("durability", ("durable", "long lasting", "sturdy"), review_themes=("sturdiness", "cushion_wear", "gas_lift")),
    ),
    comparison=("upholstery", "lumbar_support", "armrests", "headrest", "recline", "frame_material", "weight_capacity_g", "assembly_required", "warranty_months"),
)

CATEGORIES = [FURNITURE, OFFICE_CHAIR]
