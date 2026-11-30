"""Illustrative city presets (0-10 factor scores). These are NOT official measurements:
they are starting points so the GUI can be demonstrated. Every slider can be edited."""

FACTORS = [
    # key, label, group, hint
    ("MonsoonIntensity", "Monsoon intensity", "Climate", "How heavy and persistent the monsoon rain is."),
    ("ClimateChange", "Climate change impact", "Climate", "Observed shift towards extreme rainfall."),
    ("CoastalVulnerability", "Coastal vulnerability", "Climate", "Exposure to storm surge and sea-level rise."),
    ("Landslides", "Landslide susceptibility", "Climate", "Slope instability that blocks rivers and drains."),
    ("TopographyDrainage", "Topography drainage", "Terrain & Water", "How well the terrain lets water run off."),
    ("RiverManagement", "River management", "Terrain & Water", "Condition of river training works and embankments."),
    ("Siltation", "Siltation", "Terrain & Water", "Sediment build-up reducing channel capacity."),
    ("Watersheds", "Watershed condition", "Terrain & Water", "Health of the catchment feeding the river."),
    ("WetlandLoss", "Wetland loss", "Terrain & Water", "Loss of natural flood storage."),
    ("DamsQuality", "Dams quality", "Terrain & Water", "Structural and operational quality of dams."),
    ("Deforestation", "Deforestation", "Human Activity", "Tree-cover loss that speeds up runoff."),
    ("Urbanization", "Urbanization", "Human Activity", "Sealed surfaces and built-up area."),
    ("AgriculturalPractices", "Agricultural practices", "Human Activity", "Land use that increases runoff or erosion."),
    ("Encroachments", "Encroachments", "Human Activity", "Construction on river banks and drains."),
    ("PopulationScore", "Population pressure", "Human Activity", "Number of people exposed."),
    ("DrainageSystems", "Drainage systems", "Infrastructure & Governance", "Capacity and upkeep of urban drains."),
    ("DeterioratingInfrastructure", "Deteriorating infrastructure", "Infrastructure & Governance", "Ageing bridges, canals and embankments."),
    ("IneffectiveDisasterPreparedness", "Weak disaster preparedness", "Infrastructure & Governance", "Gaps in warning, shelters and response."),
    ("InadequatePlanning", "Inadequate planning", "Infrastructure & Governance", "Poor land-use and flood-zone planning."),
    ("PoliticalFactors", "Political factors", "Infrastructure & Governance", "Governance issues that slow flood management."),
]

TIPS = {
    "MonsoonIntensity": "Track PMD rainfall outlooks daily and pre-position pumps and rescue teams.",
    "ClimateChange": "Plan for rainfall extremes beyond historical records when sizing drains and embankments.",
    "CoastalVulnerability": "Protect mangroves and coastal embankments, and rehearse coastal evacuation.",
    "Landslides": "Stabilise slopes, monitor debris-blocked streams and close unsafe roads early.",
    "TopographyDrainage": "Restore natural drainage lines and keep low-lying channels open.",
    "RiverManagement": "Inspect and reinforce embankments before the monsoon season.",
    "Siltation": "Schedule desilting of channels and canals before peak flow.",
    "Watersheds": "Protect upstream catchments with tree cover and check-dams.",
    "WetlandLoss": "Stop wetland filling and restore floodplain storage.",
    "DamsQuality": "Audit spillways and publish dam release schedules to downstream areas.",
    "Deforestation": "Run upstream reforestation and enforce logging rules.",
    "Urbanization": "Add permeable surfaces, retention ponds and enforce zoning in flood plains.",
    "AgriculturalPractices": "Promote terracing, cover crops and field-edge buffers to slow runoff.",
    "Encroachments": "Clear encroachments from river banks and storm drains.",
    "PopulationScore": "Map the most exposed neighbourhoods and prepare household evacuation plans.",
    "DrainageSystems": "Clean and upgrade storm drains before the rains arrive.",
    "DeterioratingInfrastructure": "Repair bridges, culverts and canals that show structural wear.",
    "IneffectiveDisasterPreparedness": "Hold evacuation drills, stock shelters and confirm warning channels.",
    "InadequatePlanning": "Update flood-zone maps and block new building in high-risk areas.",
    "PoliticalFactors": "Assign clear flood-management responsibility between agencies.",
}

def _p(**kw):
    return kw

# order of values follows FACTORS keys
CITIES = [
    dict(id="sukkur", name="Sukkur", province="Sindh", lat=27.7052, lon=68.8574,
         f=dict(MonsoonIntensity=7, ClimateChange=7, CoastalVulnerability=3, Landslides=2, TopographyDrainage=7, RiverManagement=7, Siltation=8, Watersheds=6, WetlandLoss=6, DamsQuality=6, Deforestation=5, Urbanization=6, AgriculturalPractices=7, Encroachments=8, PopulationScore=7, DrainageSystems=7, DeterioratingInfrastructure=7, IneffectiveDisasterPreparedness=7, InadequatePlanning=7, PoliticalFactors=6), level="High"),
    dict(id="jacobabad", name="Jacobabad", province="Sindh", lat=28.2769, lon=68.4514,
         f=dict(MonsoonIntensity=6, ClimateChange=7, CoastalVulnerability=2, Landslides=1, TopographyDrainage=7, RiverManagement=6, Siltation=6, Watersheds=5, WetlandLoss=5, DamsQuality=5, Deforestation=4, Urbanization=4, AgriculturalPractices=6, Encroachments=6, PopulationScore=5, DrainageSystems=7, DeterioratingInfrastructure=7, IneffectiveDisasterPreparedness=7, InadequatePlanning=7, PoliticalFactors=6), level="Medium"),
    dict(id="karachi", name="Karachi", province="Sindh", lat=24.8607, lon=67.0011,
         f=dict(MonsoonIntensity=6, ClimateChange=7, CoastalVulnerability=8, Landslides=1, TopographyDrainage=6, RiverManagement=4, Siltation=7, Watersheds=4, WetlandLoss=7, DamsQuality=4, Deforestation=5, Urbanization=9, AgriculturalPractices=3, Encroachments=9, PopulationScore=10, DrainageSystems=8, DeterioratingInfrastructure=7, IneffectiveDisasterPreparedness=6, InadequatePlanning=8, PoliticalFactors=7), level="Medium"),
    dict(id="multan", name="Multan", province="Punjab", lat=30.1575, lon=71.5249,
         f=dict(MonsoonIntensity=6, ClimateChange=6, CoastalVulnerability=2, Landslides=1, TopographyDrainage=6, RiverManagement=6, Siltation=6, Watersheds=5, WetlandLoss=5, DamsQuality=5, Deforestation=4, Urbanization=7, AgriculturalPractices=6, Encroachments=7, PopulationScore=8, DrainageSystems=6, DeterioratingInfrastructure=6, IneffectiveDisasterPreparedness=5, InadequatePlanning=6, PoliticalFactors=5), level="Medium"),
    dict(id="muzaffargarh", name="Muzaffargarh", province="Punjab", lat=30.0703, lon=71.1933,
         f=dict(MonsoonIntensity=7, ClimateChange=6, CoastalVulnerability=2, Landslides=1, TopographyDrainage=7, RiverManagement=7, Siltation=7, Watersheds=6, WetlandLoss=5, DamsQuality=5, Deforestation=4, Urbanization=5, AgriculturalPractices=7, Encroachments=7, PopulationScore=6, DrainageSystems=7, DeterioratingInfrastructure=7, IneffectiveDisasterPreparedness=7, InadequatePlanning=7, PoliticalFactors=6), level="High"),
    dict(id="rajanpur", name="Rajanpur", province="Punjab", lat=29.1044, lon=70.3302,
         f=dict(MonsoonIntensity=7, ClimateChange=6, CoastalVulnerability=2, Landslides=3, TopographyDrainage=8, RiverManagement=7, Siltation=7, Watersheds=7, WetlandLoss=5, DamsQuality=5, Deforestation=5, Urbanization=4, AgriculturalPractices=6, Encroachments=7, PopulationScore=5, DrainageSystems=8, DeterioratingInfrastructure=7, IneffectiveDisasterPreparedness=8, InadequatePlanning=8, PoliticalFactors=6), level="High"),
    dict(id="lahore", name="Lahore", province="Punjab", lat=31.5204, lon=74.3587,
         f=dict(MonsoonIntensity=6, ClimateChange=6, CoastalVulnerability=1, Landslides=1, TopographyDrainage=5, RiverManagement=5, Siltation=5, Watersheds=4, WetlandLoss=5, DamsQuality=4, Deforestation=3, Urbanization=9, AgriculturalPractices=4, Encroachments=7, PopulationScore=9, DrainageSystems=7, DeterioratingInfrastructure=5, IneffectiveDisasterPreparedness=4, InadequatePlanning=6, PoliticalFactors=5), level="Medium"),
    dict(id="burewala", name="Burewala", province="Punjab", lat=30.1667, lon=72.6500,
         f=dict(MonsoonIntensity=5, ClimateChange=5, CoastalVulnerability=1, Landslides=1, TopographyDrainage=5, RiverManagement=5, Siltation=5, Watersheds=4, WetlandLoss=4, DamsQuality=4, Deforestation=3, Urbanization=5, AgriculturalPractices=6, Encroachments=5, PopulationScore=6, DrainageSystems=5, DeterioratingInfrastructure=5, IneffectiveDisasterPreparedness=5, InadequatePlanning=5, PoliticalFactors=4), level="Low"),
    dict(id="islamabad", name="Islamabad", province="ICT", lat=33.6844, lon=73.0479,
         f=dict(MonsoonIntensity=6, ClimateChange=5, CoastalVulnerability=1, Landslides=4, TopographyDrainage=4, RiverManagement=3, Siltation=3, Watersheds=4, WetlandLoss=3, DamsQuality=3, Deforestation=4, Urbanization=6, AgriculturalPractices=2, Encroachments=5, PopulationScore=6, DrainageSystems=4, DeterioratingInfrastructure=3, IneffectiveDisasterPreparedness=3, InadequatePlanning=4, PoliticalFactors=3), level="Low"),
    dict(id="nowshera", name="Nowshera", province="Khyber Pakhtunkhwa", lat=34.0153, lon=71.9747,
         f=dict(MonsoonIntensity=7, ClimateChange=6, CoastalVulnerability=1, Landslides=5, TopographyDrainage=6, RiverManagement=7, Siltation=7, Watersheds=7, WetlandLoss=4, DamsQuality=5, Deforestation=6, Urbanization=6, AgriculturalPractices=5, Encroachments=8, PopulationScore=6, DrainageSystems=6, DeterioratingInfrastructure=6, IneffectiveDisasterPreparedness=6, InadequatePlanning=7, PoliticalFactors=5), level="High"),
    dict(id="swat", name="Swat (Mingora)", province="Khyber Pakhtunkhwa", lat=34.7717, lon=72.3600,
         f=dict(MonsoonIntensity=7, ClimateChange=7, CoastalVulnerability=1, Landslides=8, TopographyDrainage=6, RiverManagement=6, Siltation=6, Watersheds=7, WetlandLoss=3, DamsQuality=4, Deforestation=8, Urbanization=5, AgriculturalPractices=4, Encroachments=9, PopulationScore=5, DrainageSystems=5, DeterioratingInfrastructure=6, IneffectiveDisasterPreparedness=6, InadequatePlanning=7, PoliticalFactors=5), level="High"),
    dict(id="gilgit", name="Gilgit", province="Gilgit-Baltistan", lat=35.9208, lon=74.3080,
         f=dict(MonsoonIntensity=4, ClimateChange=8, CoastalVulnerability=1, Landslides=9, TopographyDrainage=5, RiverManagement=5, Siltation=5, Watersheds=6, WetlandLoss=2, DamsQuality=3, Deforestation=4, Urbanization=3, AgriculturalPractices=2, Encroachments=5, PopulationScore=3, DrainageSystems=4, DeterioratingInfrastructure=5, IneffectiveDisasterPreparedness=6, InadequatePlanning=5, PoliticalFactors=4), level="Medium"),
    dict(id="quetta", name="Quetta", province="Balochistan", lat=30.1798, lon=66.9750,
         f=dict(MonsoonIntensity=3, ClimateChange=6, CoastalVulnerability=1, Landslides=5, TopographyDrainage=5, RiverManagement=4, Siltation=4, Watersheds=4, WetlandLoss=3, DamsQuality=4, Deforestation=3, Urbanization=5, AgriculturalPractices=3, Encroachments=5, PopulationScore=5, DrainageSystems=5, DeterioratingInfrastructure=5, IneffectiveDisasterPreparedness=6, InadequatePlanning=5, PoliticalFactors=5), level="Low"),
    dict(id="dera-ghazi-khan", name="Dera Ghazi Khan", province="Punjab", lat=30.0489, lon=70.6455,
         f=dict(MonsoonIntensity=7, ClimateChange=6, CoastalVulnerability=2, Landslides=4, TopographyDrainage=8, RiverManagement=7, Siltation=7, Watersheds=7, WetlandLoss=4, DamsQuality=5, Deforestation=5, Urbanization=5, AgriculturalPractices=6, Encroachments=7, PopulationScore=6, DrainageSystems=7, DeterioratingInfrastructure=7, IneffectiveDisasterPreparedness=7, InadequatePlanning=7, PoliticalFactors=6), level="High"),
]
