"""
Simplex Fire Alarm Terminology Bridge
=====================================
Solves the problem where LLM fails to match:
  - "ASD" in BOQ  ↔  "Aspirating Smoke Detector" in spec
  - "Horn Flasher" in BOQ  ↔  "Visual Notification Appliance" in spec

Three-layer solution:
  1. SYNONYM DICTIONARY — industry term mappings
  2. BOQ ENRICHER — expands abbreviations in your BOQ before sending to LLM
  3. IMPROVED SYSTEM PROMPT — teaches LLM to think like a fire alarm engineer
"""

import json
import re
from typing import Optional

# ============================================================
# LAYER 1: FIRE ALARM SYNONYM DICTIONARY
# ============================================================
# 
# This maps common abbreviations, trade names, and alternate
# terminology used in fire alarm industry. Each entry has:
#   - "terms": all equivalent terms (any of these = same thing)
#   - "category": for BOQ matching
#   - "description": what it actually is (sent to LLM for context)
#
# You should CUSTOMIZE this based on your actual Simplex product
# portfolio and the way your team writes quotations.

FIRE_ALARM_SYNONYMS = [
    {
        "terms": [
            "ASD", "ASDS", "Aspirating Smoke Detector",
            "Aspirating Smoke Detection System",
            "Aspirating Detector System",
            "Air Sampling Smoke Detector",
            "Air Sampling Smoke Detection",
            "Air Sampling System",
            "VESDA", "Laser-based Aspirating Detector",
            "Very Early Smoke Detection Apparatus",
            "Air-sampling pipe network detector"
        ],
        "category": "aspirating",
        "description": "Aspirating Smoke Detection System — uses a pipe network with sampling holes to actively draw air to a laser-based smoke detector. Includes pipe network, laser detector, power supplies, filters, and interface modules."
    },
    {
        "terms": [
            "Horn Flasher", "Horn/Flasher", "Horn Strobe",
            "Horn/Strobe", "H/S", "Audible Visual",
            "Audible/Visual", "AV Device", "A/V Device",
            "Sounder Beacon", "Sounder/Beacon", "S/B",
            "Notification Appliance", "Alarm Notification Appliance",
            "Visible Alarm Device", "Visual Notification Appliance",
            "Horn with Strobe Light", "Audible Visible Notification",
            "Fire Alarm Sounder with Flasher",
            "Combined Audible Visual Signal",
            "Wall Mount Horn Strobe",
            "Ceiling Mount Horn Strobe",
            "TrueAlert", "TrueAlert ES"
        ],
        "category": "horn_strobe",
        "description": "Combined Audible-Visual Notification Appliance — a horn (sounder) combined with a strobe (flasher/beacon) in one unit. Provides both audible and visible fire alarm notification."
    },
    {
        "terms": [
            "Horn", "Sounder", "Audible Signal",
            "Audible Notification Appliance",
            "Alarm Bell", "Fire Alarm Horn",
            "Electronic Horn"
        ],
        "category": "horn",
        "description": "Audible-only Notification Appliance — horn or sounder for audible fire alarm notification."
    },
    {
        "terms": [
            "Strobe", "Flasher", "Beacon",
            "Strobe Light", "Visual Signal",
            "Visible Notification Appliance",
            "Xenon Strobe", "LED Strobe",
            "Flash Light", "Visual Alarm Device"
        ],
        "category": "strobe",
        "description": "Visible-only Notification Appliance — strobe light (flasher/beacon) for visual fire alarm notification. May be xenon or LED type."
    },
    {
        "terms": [
            "MCP", "Manual Call Point", "Pull Station",
            "Manual Station", "Manual Pull Station",
            "Break Glass", "Break Glass Unit",
            "Manual Alarm Station",
            "Fire Alarm Pull Station",
            "Double Action Pull Station",
            "Manual Fire Alarm Box"
        ],
        "category": "manual_station",
        "description": "Manual Fire Alarm Initiating Device — pull station or manual call point that allows occupants to manually initiate a fire alarm."
    },
    {
        "terms": [
            "Photo Detector", "Photoelectric Detector",
            "Photoelectric Smoke Detector",
            "Optical Smoke Detector",
            "Photo Smoke", "PE Detector",
            "Smoke Detector", "SD",
            "Analog Addressable Smoke Detector",
            "TrueAlarm Smoke Detector",
            "Intelligent Smoke Detector"
        ],
        "category": "smoke_detector",
        "description": "Photoelectric (Optical) Smoke Detector — uses light scattering principle to detect smoke particles. Analog addressable type communicates sensitivity data to the panel."
    },
    {
        "terms": [
            "Multi-Criteria Detector", "Multi Criteria",
            "Multi-Sensor Detector", "Multi Sensor",
            "Combined Detector", "Combo Detector",
            "Multi-Criteria Fire/Smoke Detector",
            "Smoke/Heat Detector", "Smoke Heat Combo",
            "TrueAlarm Multi-Criteria",
            "Intelligent Multi-Criteria"
        ],
        "category": "multi_criteria",
        "description": "Multi-Criteria Detector — combines photoelectric smoke sensing and thermal (heat) sensing in one device with a microprocessor that compares readings against fire signature databases to reduce false alarms."
    },
    {
        "terms": [
            "Heat Detector", "HD", "Thermal Detector",
            "Rate of Rise Detector", "ROR Detector",
            "Fixed Temperature Detector",
            "Combination Heat Detector",
            "Rate of Rise/Fixed Temperature",
            "Thermal Sensor", "Heat Sensor"
        ],
        "category": "heat_detector",
        "description": "Heat (Thermal) Detector — actuated by fixed temperature threshold (57°C or 88°C) and/or rate of rise exceeding 9°C/min."
    },
    {
        "terms": [
            "Beam Detector", "Beam Smoke Detector",
            "Reflected Beam Detector", "Linear Beam",
            "Projected Beam Detector",
            "Beam-Type Smoke Detector",
            "Optical Beam Detector",
            "Linear Beam Smoke Detector"
        ],
        "category": "beam_detector",
        "description": "Beam-Type Smoke Detector — single-ended reflected beam detector with transmitter/receiver unit and reflector, for large open areas."
    },
    {
        "terms": [
            "Duct Detector", "Duct Smoke Detector",
            "In-Duct Detector", "HVAC Detector",
            "Air Duct Detector", "DSD",
            "Duct Mounted Smoke Detector",
            "Sampling Tube Detector"
        ],
        "category": "duct_detector",
        "description": "Duct Smoke Detector — photoelectric detector with sampling tube installed in HVAC ductwork to detect smoke in air handling systems."
    },
    {
        "terms": [
            "Monitor Module", "MM", "IAM",
            "Input Module", "Addressable Monitor Module",
            "Addressable Input Module",
            "Intelligent Addressable Module",
            "Supervisory Module",
            "Zone Monitor Module"
        ],
        "category": "monitor_module",
        "description": "Addressable Monitor Module — connects conventional alarm initiating devices (N.O. dry contacts) to the addressable fire alarm loop."
    },
    {
        "terms": [
            "Control Module", "CM", "Relay Module",
            "Output Module", "Addressable Control Module",
            "Addressable Output Module",
            "Addressable Relay Module",
            "Signal Module", "NAC Module",
            "Notification Appliance Circuit Module"
        ],
        "category": "control_module",
        "description": "Addressable Control Module — controls and supervises conventional NACs or relay outputs from the addressable fire alarm loop."
    },
    {
        "terms": [
            "Isolator Module", "Isolator", "ISO",
            "Fault Isolator", "Short Circuit Isolator",
            "Loop Isolator", "SLC Isolator",
            "IDNet Isolator"
        ],
        "category": "isolator",
        "description": "Isolator Module — automatically isolates wire-to-wire short circuits on the SLC loop. Required minimum one per floor or zone."
    },
    {
        "terms": [
            "Door Holder", "Magnetic Door Holder",
            "Door Hold Open", "Mag Holder",
            "Electromagnetic Door Holder",
            "Fire Door Holder",
            "Door Retainer", "Door Release"
        ],
        "category": "door_holder",
        "description": "Electromagnetic Door Holder — holds fire/smoke doors open and releases them upon fire alarm activation."
    },
    {
        "terms": [
            "Speaker", "Fire Speaker", "Voice Speaker",
            "Evacuation Speaker", "Voice Evacuation Speaker",
            "PA Speaker", "Fire Rated Speaker",
            "Emergency Speaker",
            "Ceiling Speaker", "Wall Speaker",
            "Voice Speaker with Strobe"
        ],
        "category": "speaker",
        "description": "Voice Evacuation Speaker — fire-rated speaker for emergency voice alarm/evacuation system. May be combined with strobe."
    },
    {
        "terms": [
            "FACP", "Fire Alarm Control Panel",
            "Fire Alarm Panel", "FAP",
            "Control Panel", "Main Panel",
            "MFACP", "Main Fire Alarm Control Panel",
            "Fire Alarm Control Unit", "FACU",
            "4100ES", "4100U", "4010", "4020",
            "Simplex Panel"
        ],
        "category": "panel",
        "description": "Fire Alarm Control Panel — the main intelligent fire alarm control unit that monitors and controls all fire alarm system devices and functions."
    },
    {
        "terms": [
            "Battery", "Standby Battery",
            "Backup Battery", "Emergency Battery",
            "SLA Battery", "VRLA Battery",
            "Sealed Lead Acid Battery",
            "Secondary Power Supply"
        ],
        "category": "battery",
        "description": "Emergency Power Supply Battery — valve-regulated sealed lead acid battery for secondary (backup) power supply."
    },
    {
        "terms": [
            "FFT", "Firefighters Telephone",
            "Firefighter Phone", "Fire Phone",
            "Fire Telephone", "Emergency Phone",
            "Firefighter Handset",
            "Two-Way Communication Station",
            "Fire Warden Phone"
        ],
        "category": "telephone",
        "description": "Firefighters' Telephone Station — dedicated two-way telephone communication handset for firefighter use during emergencies."
    },
    {
        "terms": [
            "EOL", "End of Line", "End of Line Resistor",
            "EOLR", "Supervision Resistor",
            "Line Supervision"
        ],
        "category": "accessory",
        "description": "End of Line Resistor — supervision component at the end of initiating or notification circuits."
    },
    {
        "terms": [
            "Detector Base", "Base", "Mounting Base",
            "Twist Lock Base", "Standard Base",
            "Sounder Base", "Isolator Base",
            "Relay Base"
        ],
        "category": "base",
        "description": "Detector Mounting Base — twist-lock base for mounting smoke/heat detectors. May include sounder or isolator functionality."
    },
    {
        "terms": [
            "Annunciator", "Remote Annunciator",
            "Graphic Annunciator", "LED Annunciator",
            "Zone Annunciator", "Fire Annunciator Panel",
            "Remote Display", "Mimic Panel"
        ],
        "category": "annunciator",
        "description": "Remote Annunciator — remote display panel showing system status, zone information, and alarm/trouble indications."
    },
    {
        "terms": [
            "NRT", "Network Reporting Terminal",
            "Fire Alarm Workstation", "FAW",
            "Workstation", "Monitoring Workstation",
            "TrueSite", "TrueSite Workstation",
            "Graphic Workstation", "Fire Command Station"
        ],
        "category": "workstation",
        "description": "Fire Alarm Workstation / Network Reporting Terminal — PC-based graphical monitoring and control station for the fire alarm network."
    },
    {
        "terms": [
            "NAC Expander", "NAC Panel",
            "Remote Power Supply", "Booster Power Supply",
            "Notification Power Supply",
            "Remote NAC", "Power Expander",
            "Auxiliary Power Supply"
        ],
        "category": "power_supply",
        "description": "Remote Power Supply / NAC Expander — provides additional supervised power for notification appliance circuits."
    },
    {
        "terms": [
            "DACT", "Dialer", "Auto Dialer",
            "Digital Alarm Communicator",
            "Digital Communicator",
            "Alarm Communicator Transmitter",
            "Digital Alarm Communicator Transmitter"
        ],
        "category": "autodialer",
        "description": "Digital Alarm Communicator Transmitter (DACT) — automatically transmits alarm/supervisory/trouble signals to a remote monitoring station via telephone lines."
    },
    {
        "terms": [
            "FP Cable", "Fire Proof Cable", "Fire Cable",
            "Fire Rated Cable", "Fire Resistant Cable",
            "FP200", "FP 200", "MICC",
            "Mineral Insulated Cable",
            "Fire Alarm Cable", "FA Cable",
            "SLC Cable", "Loop Cable",
            "CWZ Cable", "BS 6387 Cable"
        ],
        "category": "cable",
        "description": "Fire Rated Cable — fire resistant cable complying with BS 6387 (CWZ) for fire alarm system wiring."
    },
    {
        "terms": [
            "Guard", "Wire Guard", "Cage",
            "Protective Guard", "Detector Guard",
            "Device Guard", "Protective Cage",
            "Anti-Vandal Guard"
        ],
        "category": "guard",
        "description": "Protective Wire Guard/Cage — welded wire mesh guard for physical protection of detectors and notification appliances."
    },
    {
        "terms": [
            "Laser Detector", "Laser Smoke Detector",
            "Laser-based Detector",
            "Laser-based Photoelectric Detector",
            "High Sensitivity Detector",
            "Laser Photoelectric"
        ],
        "category": "laser_detector",
        "description": "Laser-based Photoelectric Smoke Detector — uses a laser diode for higher signal-to-noise ratio than traditional photoelectric sensors."
    },
]


def build_synonym_lookup() -> dict:
    """Build a fast lookup: any term → full synonym entry."""
    lookup = {}
    for entry in FIRE_ALARM_SYNONYMS:
        for term in entry["terms"]:
            lookup[term.lower()] = entry
    return lookup


SYNONYM_LOOKUP = build_synonym_lookup()


# ============================================================
# LAYER 2: BOQ ENRICHER
# ============================================================
#
# This pre-processes your BOQ BEFORE sending it to the LLM.
# It adds expanded descriptions so the LLM can match terminology.

def enrich_boq_item(item: dict) -> dict:
    """Enrich a single BOQ item with expanded terminology.
    
    Input:  {"part_number": "xxx", "description": "ASD System", ...}
    Output: {"part_number": "xxx", "description": "ASD System", 
             "expanded_description": "Aspirating Smoke Detection System...",
             "also_known_as": ["VESDA", "Air Sampling...", ...], ...}
    """
    enriched = dict(item)  # Copy
    desc = item.get("description", "")
    
    # Try to match against synonym dictionary
    matched_synonyms = []
    also_known_as = set()
    
    # Strategy 1: Check if any synonym term appears in the description
    desc_lower = desc.lower()
    for entry in FIRE_ALARM_SYNONYMS:
        for term in entry["terms"]:
            if term.lower() in desc_lower:
                matched_synonyms.append(entry)
                also_known_as.update(entry["terms"])
                break
    
    # Strategy 2: Check individual words for abbreviation matches
    words = re.findall(r'\b[A-Z]{2,}\b', desc)  # Find uppercase abbreviations
    for word in words:
        if word.lower() in SYNONYM_LOOKUP:
            entry = SYNONYM_LOOKUP[word.lower()]
            if entry not in matched_synonyms:
                matched_synonyms.append(entry)
                also_known_as.update(entry["terms"])
    
    if matched_synonyms:
        # Build expanded description
        expanded_parts = []
        for syn in matched_synonyms:
            expanded_parts.append(syn["description"])
        
        enriched["expanded_description"] = " | ".join(expanded_parts)
        # Remove the original description from also_known_as to avoid redundancy
        also_known_as.discard(desc)
        enriched["also_known_as"] = sorted(also_known_as)[:10]  # Limit to 10
    else:
        enriched["expanded_description"] = desc
        enriched["also_known_as"] = []
    
    return enriched


def enrich_full_boq(boq_items: list[dict]) -> list[dict]:
    """Enrich all BOQ items with expanded terminology."""
    return [enrich_boq_item(item) for item in boq_items]


# ============================================================
# LAYER 3: IMPROVED SYSTEM PROMPT
# ============================================================
#
# The key changes from the original prompt:
# 1. Explicit instruction to understand trade terminology
# 2. Synonym awareness section
# 3. "Think like an engineer" not "match text literally"

IMPROVED_SYSTEM_PROMPT = """You are a senior fire alarm systems engineer with 20+ years of hands-on experience with Simplex fire alarm systems by Johnson Controls. You are preparing a specification compliance statement for Al Hammadi Hospital, Olaya Branch.

## YOUR TASK
For each specification clause, determine compliance status based on the Simplex quotation/BOQ data provided.

## CRITICAL: TERMINOLOGY MATCHING RULES

Fire alarm industry uses many abbreviations, trade names, and alternate terms for the same product. You MUST recognize these equivalences:

**YOU MUST UNDERSTAND THAT:**
- "ASD" = "Aspirating Smoke Detector" = "Aspirating Smoke Detection System" = "Air Sampling Smoke Detector" = "VESDA"
- "Horn Flasher" = "Horn/Strobe" = "Horn Strobe" = "Audible/Visual Notification Appliance" = "Sounder Beacon" = "AV Device"
- "Flasher" = "Strobe" = "Beacon" = "Visible Notification Appliance" = "Visual Signal"
- "Horn" = "Sounder" = "Audible Notification Appliance" = "Audible Signal"
- "MCP" = "Manual Call Point" = "Pull Station" = "Manual Station" = "Manual Fire Alarm Box"
- "Photo Detector" = "Photoelectric Smoke Detector" = "Optical Smoke Detector"
- "MM" = "Monitor Module" = "IAM" = "Addressable Monitor Module" = "Input Module"
- "CM" = "Control Module" = "Relay Module" = "Output Module"
- "FFT" = "Firefighters Telephone" = "Fire Phone" = "Emergency Phone"
- "NRT" = "Network Reporting Terminal" = "Fire Alarm Workstation"
- "FACP" = "Fire Alarm Control Panel" = "Main Panel"
- "EOL" = "End of Line Resistor"
- "FP Cable" = "Fire Proof Cable" = "Fire Rated Cable" = "FP200" = "MICC"
- "DACT" = "Auto Dialer" = "Digital Alarm Communicator Transmitter"
- "NAC" = "Notification Appliance Circuit"
- "SLC" = "Signaling Line Circuit"
- "IDC" = "Initiating Device Circuit"

**MATCHING PROCEDURE — FOLLOW THIS EXACTLY:**
Before marking any item as "Not Comply" or "not offered", you MUST:

1. Read the spec requirement and identify WHAT TYPE of device/capability it needs
2. Search the ENTIRE BOQ for ANY item that could fulfill this requirement
3. Consider ALL possible names/abbreviations for that device type
4. Check the "expanded_description" and "also_known_as" fields in the BOQ data
5. ONLY mark "Not Comply" if you have thoroughly checked and the device type is genuinely absent

**EXAMPLE OF CORRECT MATCHING:**
- Spec says: "Aspirating Detector System including air-sampling pipe network, laser-based detector..."
- BOQ has: "ASD System with piping and accessories" 
- CORRECT: Match these — "ASD" IS an Aspirating Detector System → "Comply"
- WRONG: "Aspirating Detector not offered" — this is a terminology matching failure

- Spec says: "Visible Alarm Devices: Xenon strobe lights..."
- BOQ has: "Horn Flasher, Wall Mount, Red"
- CORRECT: "Horn Flasher" includes both horn AND flasher (strobe). The flasher component satisfies the visible alarm requirement → "Comply" (or check if standalone strobes are also needed)
- WRONG: "No visible notification appliance offered" — Horn Flasher IS a visible notification appliance

## COMPLIANCE DETERMINATION RULES

1. **NEVER GUESS PART NUMBERS**: Only cite part numbers from the provided BOQ. If unsure, mark "UNCERTAIN".

2. **COMPLIANCE STATUS:**
   - "Comply" = BOQ contains a product that satisfies this requirement. Cite part number.
   - "Not Comply" = After thorough search using all alternate terminology, the required device/capability is genuinely not in the BOQ.
   - "Partial" = Some aspects met but not all. Explain gaps.
   - "N/A" = Not applicable (e.g., "By Owner" items, definition clauses).
   - "UNCERTAIN" = Cannot determine. State what you need as: "QUESTION: [specific question]"

3. **SCOPE ITEMS**: Clauses marked "(By owner)" → "N/A" unless BOQ explicitly includes them.

4. **OUTPUT FORMAT**: Respond ONLY in valid JSON array. No markdown, no backticks, no preamble:
   [
     {
       "section": "2.4",
       "para": "G",
       "sub_para": "2",
       "sub_sub_para": "",
       "status": "Comply",
       "simplex_part": "from BOQ only",
       "remarks": "ASD system in BOQ matches Aspirating Detector System requirement"
     }
   ]

5. **WHEN IN DOUBT — ASK, DON'T GUESS**: Set "UNCERTAIN" with a QUESTION."""


# ============================================================
# TERMINOLOGY REFERENCE BLOCK (sent with each API call)
# ============================================================

def generate_terminology_reference() -> str:
    """Generate a compact terminology reference to include in API calls."""
    lines = ["## FIRE ALARM TERMINOLOGY QUICK REFERENCE",
             "The following terms are EQUIVALENT in the fire alarm industry:",
             ""]
    
    for entry in FIRE_ALARM_SYNONYMS:
        # Show top 5 most common terms
        top_terms = entry["terms"][:6]
        lines.append(f"• {' = '.join(top_terms)}")
        if len(entry["terms"]) > 6:
            lines.append(f"  (also: {', '.join(entry['terms'][6:10])})")
    
    return "\n".join(lines)


TERMINOLOGY_REFERENCE = generate_terminology_reference()


# ============================================================
# ENHANCED API CALL BUILDER
# ============================================================

def build_enhanced_user_prompt(
    section_id: str,
    section_title: str,
    spec_clauses: list[dict],
    enriched_boq: list[dict],
    part_reference: str = ""
) -> str:
    """Build the user prompt with enriched BOQ and terminology reference."""
    
    return f"""## SPECIFICATION SECTION TO EVALUATE

Section {section_id} — {section_title}
Al Hammadi Hospital, Olaya Branch, Fire Alarm System (Section 16721)

### Specification Clauses:
{json.dumps(spec_clauses, indent=2)}

### SIMPLEX BOQ / QUOTATION DATA (with expanded terminology):
{json.dumps(enriched_boq, indent=2)}

{TERMINOLOGY_REFERENCE}

### PART REFERENCE:
{part_reference}

### CRITICAL REMINDER BEFORE YOU ANSWER:
- "ASD" in the BOQ IS an "Aspirating Smoke Detector" — do NOT say it's not offered
- "Horn Flasher" IS a combined audible + visible notification appliance
- Check "also_known_as" and "expanded_description" fields in the BOQ
- Search the ENTIRE BOQ before marking anything as "Not Comply"
- If in doubt, mark "UNCERTAIN" with a QUESTION — never mark "Not Comply" due to terminology mismatch

### INSTRUCTIONS:
1. Evaluate EACH clause against the BOQ
2. Use the terminology reference to match equivalent terms  
3. Cite specific part numbers from the BOQ
4. Return ONLY a JSON array — no other text"""


# ============================================================
# USAGE EXAMPLE / INTEGRATION
# ============================================================

def demo_enrichment():
    """Show how BOQ enrichment works."""
    
    sample_boq = [
        {
            "item": 1,
            "part_number": "4098-9714",
            "description": "Photo Detector",
            "quantity": 350,
            "category": "smoke_detector"
        },
        {
            "item": 2,
            "part_number": "VESDA-E-VEA",
            "description": "ASD with piping and accessories",
            "quantity": 5,
            "category": "aspirating"
        },
        {
            "item": 3,
            "part_number": "4905-9938",
            "description": "Horn Flasher, Wall Mount, Red, Addressable",
            "quantity": 200,
            "category": "horn_strobe"
        },
        {
            "item": 4,
            "part_number": "4090-9001",
            "description": "MCP Double Action",
            "quantity": 80,
            "category": "manual_station"
        },
        {
            "item": 5,
            "part_number": "4090-9118",
            "description": "MM - Monitor Module",
            "quantity": 120,
            "category": "monitor_module"
        },
    ]
    
    print("=" * 60)
    print("BOQ ENRICHMENT DEMO")
    print("=" * 60)
    
    for item in sample_boq:
        enriched = enrich_boq_item(item)
        print(f"\nOriginal:  {item['description']}")
        print(f"Expanded:  {enriched['expanded_description']}")
        if enriched['also_known_as']:
            print(f"Also known as: {', '.join(enriched['also_known_as'][:5])}")
        print("-" * 40)
    
    print("\n\nTERMINOLOGY REFERENCE (sent with every API call):")
    print("=" * 60)
    print(TERMINOLOGY_REFERENCE)


if __name__ == "__main__":
    demo_enrichment()
