from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AxisOption:
    code: str
    label: str
    definition: str


AXIS_A = [
    AxisOption('ADMIN_CONTRACTUAL', 'Administrative / Contractual', 'General contract clauses, sequencing, permits, general conditions, approved-equal language, interruptions and contractual obligations.'),
    AxisOption('CODES_STANDARDS', 'Codes / Standards / Listings / Authority', 'NFPA, UL, EN, BS, local civil defense, AHJ, certification, approvals and listing clauses.'),
    AxisOption('SCOPE_RESPONSIBILITY', 'Scope / Responsibility / Division of Labor', 'Supply, install, supervise, by others, MEP contractor responsibility, owner responsibility.'),
    AxisOption('EXISTING_SYSTEM_CUTOVER', 'Existing System / Cutover / Temporary Operation', 'Maintain existing service, cutover, temporary operation, removal and replacement of legacy systems.'),
    AxisOption('BASIS_OF_DESIGN', 'Basis of Design / Acceptable Manufacturers', 'Single manufacturer rules, approved manufacturers, basis-of-design product, equivalency language.'),
    AxisOption('SYSTEM_ARCHITECTURE', 'System Architecture / Category / Performance Objective', 'Analogue addressable, L1/P1, point capacities, phased evacuation, pathway class, redundancy and architecture.'),
    AxisOption('PANELS_WORKSTATIONS', 'Panels / Repeaters / ECC / Workstations / Printers', 'Control panels, repeaters, command centers, graphics, printers and operator interfaces.'),
    AxisOption('NETWORK_PROTOCOL', 'Network / Protocol / Integration Backbone', 'Panel networking, BACnet, serial, TCP/IP, gateways, remote monitoring, open protocol and protocol-family constraints.'),
    AxisOption('DETECTION_DEVICES', 'Detection Devices', 'Smoke, heat, multi-sensor, beam, aspirating, flame, gas, duct and specialty detectors.'),
    AxisOption('MANUAL_INITIATION', 'Manual Initiation Devices', 'Manual call points, pull stations, protective covers, key-operated call points and their accessories.'),
    AxisOption('NOTIFICATION_EVACUATION', 'Notification / Evacuation / Voice / Strobes / Sounders', 'Horns, strobes, speakers, voice evacuation, intelligibility, candela and tone requirements.'),
    AxisOption('TELEPHONE_COMMUNICATION', 'Telephone / Emergency Communications', 'Firefighter telephones, area of refuge communication, paging and master handsets.'),
    AxisOption('INTERFACES_CONTROLS', 'Interfaces / Controls / Cause-and-Effect', 'HVAC, dampers, lifts, doors, sprinklers, pumps, BMS, security, smoke control and other interlocks.'),
    AxisOption('POWER_ELECTRICAL', 'Power / Battery / Charger / Electrical Integrity', 'Power supplies, batteries, chargers, autonomy, current draw, faults and electrical integrity.'),
    AxisOption('CABLING_CONTAINMENT', 'Cabling / Containment / Conduits / Grounding / Firestopping', 'Fire rated cabling, conduit, tray, segregation, EMC, grounding, joints, fire stopping and containment.'),
    AxisOption('INSTALLATION_MOUNTING', 'Installation / Mounting / Spacing / Accessibility / Environmental', 'Mounting heights, spacing, fixing methods, environmental limits, first in place and workmanship.'),
    AxisOption('PROGRAMMING_SOFTWARE', 'Programming / Zoning / Software / Logic', 'Programming, labels, sequences, zoning, software backups, drift compensation, sensitivity and logic.'),
    AxisOption('TESTING_COMMISSIONING', 'Testing / Commissioning / Demonstration / Witnessing', 'Pre-testing, integrated testing, witness tests, commissioning, demonstrations and training execution.'),
    AxisOption('DOCUMENTATION_HANDOVER', 'Documentation / Submittals / O&M / As-Builts / Training', 'Shop drawings, manuals, as-builts, calculations, certificates, training deliverables and closeout documentation.'),
    AxisOption('WARRANTY_MAINTENANCE', 'Warranty / Maintenance / SLA / Spares / Lifecycle', 'Warranty basis and duration, maintenance service, spare parts, response times, software support and lifecycle.'),
    AxisOption('SPECIAL_HAZARD', 'Special Hazard / Suppression / Hazardous Area', 'Suppression interfaces, clean agent, kitchen hood, foam, hazardous area and specialty protection clauses.'),
]

AXIS_B = [
    AxisOption('COMPLY', 'Comply / Meet', 'The clause requires conformity or technical compliance.'),
    AxisOption('PROVIDE', 'Provide', 'The clause requires supply or provision of an item or capability.'),
    AxisOption('SUPPLY', 'Supply', 'The clause explicitly requires supply of materials or equipment.'),
    AxisOption('INSTALL', 'Install', 'The clause requires installation or fixing on site.'),
    AxisOption('SUPERVISE', 'Supervise', 'The clause requires supervision or factory-trained oversight.'),
    AxisOption('COORDINATE', 'Coordinate', 'The clause requires coordination with other trades or disciplines.'),
    AxisOption('SUBMIT', 'Submit', 'The clause requires submittals or documentation.'),
    AxisOption('TEST', 'Test', 'The clause requires testing, inspection or verification.'),
    AxisOption('COMMISSION', 'Commission', 'The clause requires commissioning or integrated operation proving.'),
    AxisOption('TRAIN', 'Train', 'The clause requires instruction, demonstration or staff training.'),
    AxisOption('MAINTAIN', 'Maintain', 'The clause requires maintenance or service support.'),
    AxisOption('CERTIFY', 'Certify', 'The clause requires certification, approval or listing evidence.'),
    AxisOption('MONITOR_CONTROL', 'Monitor / Control / Interface', 'The clause requires a monitoring or control interface.'),
]

AXIS_C = [
    AxisOption('SIMPLEX_SUPPLY', 'Simplex supply scope', 'Equipment and product supply by the Simplex offer scope.'),
    AxisOption('SIMPLEX_PROGRAM_TNC', 'Simplex programming / testing / commissioning scope', 'Programming, testing and commissioning by Simplex scope.'),
    AxisOption('SIMPLEX_SUPERVISION', 'Simplex supervision-only scope', 'Factory trained supervision with installation by others.'),
    AxisOption('MEP_CONTRACTOR', 'Main / MEP contractor scope', 'Installation, containment, fixing, cabling and related site works by MEP contractor.'),
    AxisOption('OTHER_DISCIPLINE', 'Other specialist discipline', 'Sprinkler, BMS, access control, PAVA, HVAC or other third-party specialist scope.'),
    AxisOption('OWNER_OPERATOR', 'Owner / operator scope', 'Owner, operator or end-user provided responsibility.'),
    AxisOption('AHJ_DEPENDENT', 'Authority dependent', 'Subject to authority acceptance, civil defense or AHJ approval.'),
    AxisOption('UNASSIGNED', 'Unassigned', 'Responsibility owner not yet resolved.'),
]

AXIS_D = [
    AxisOption('DATASHEET', 'Official datasheet', 'Manufacturer datasheet or product card is primary evidence.'),
    AxisOption('MANUAL', 'Official manual / installation sheet', 'Manufacturer manual or installation instruction is primary evidence.'),
    AxisOption('LISTING_CERTIFICATE', 'Listing / approval certificate', 'UL, EN, FM, civil defense or certificate evidence is primary.'),
    AxisOption('QBOQ_OFFER', 'Project QBOQ / offer schedule', 'Commercial QBOQ or offer text is primary evidence.'),
    AxisOption('SHOP_DRAWING', 'Approved shop drawing / cause and effect', 'Project-engineered documentation is primary evidence.'),
    AxisOption('METHOD_STATEMENT', 'Method statement / first in place', 'Installation method or first-in-place evidence is primary.'),
    AxisOption('TEST_REPORT', 'Test report / witness record', 'Commissioning, witness or test report evidence is primary.'),
    AxisOption('MAINTENANCE_CONTRACT', 'Maintenance contract / SLA', 'Service agreement, response times and maintenance contract evidence is primary.'),
    AxisOption('SPECGEN_REFERENCE', 'SpecGen secondary reference', 'SpecGen corpus is helpful narrative support but secondary, not authoritative.'),
    AxisOption('ENGINEERING_REVIEW', 'Human engineering review', 'Clause requires an engineer decision or unresolved evidence review.'),
]

AXIS_A_MAP = {x.code: x for x in AXIS_A}
AXIS_B_MAP = {x.code: x for x in AXIS_B}
AXIS_C_MAP = {x.code: x for x in AXIS_C}
AXIS_D_MAP = {x.code: x for x in AXIS_D}
