"""A company's country from its SEC record, as a three-letter ISO code (LEAN's
``company_reference.country_id``).

SEC writes the business address and the place of incorporation with its own codes: US states
("CA"), Canadian provinces ("A6"), countries ("L2" Ireland).
https://www.sec.gov/submit-filings/filer-support-resources/edgar-state-country-codes

The country is where the company is run from: Alibaba (incorporated in the Cayman Islands) is CHN,
Carnival (Panama, run from Miami) USA, Medtronic (Dublin) IRL. A company that files as a foreign
issuer (20-F, 40-F) but gives a US address, its agent's or an office's, has the country it is incorporated in.
SEC keeps today's address only, so a company that has moved has today's country in every year.
"""

from __future__ import annotations

US_STATES = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY "
                "NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY X1".split())
FOREIGN_FORMS = ("20-F", "40-F")
_CODES = """
A0 CAN A1 CAN A2 CAN A3 CAN A4 CAN A5 CAN A6 CAN A7 CAN A8 CAN A9 CAN B0 CAN Z4 CAN B2 AFG Y6 ALA B3 ALB B4 DZA B5 ASM
B6 AND B7 AGO 1A AIA B8 ATA B9 ATG C1 ARG 1B ARM 1C ABW C3 AUS C4 AUT 1D AZE C5 BHS C6 BHR C7 BGD C8 BRB 1F BLR C9 BEL
D1 BLZ G6 BEN D0 BMU D2 BTN D3 BOL 1E BIH B1 BWA D4 BVT D5 BRA D6 IOT D9 BRN E0 BGR X2 BFA E2 BDI E3 KHM E4 CMR E8 CPV
E9 CYM F0 CAF F2 TCD F3 CHL F4 CHN F6 CXR F7 CCK F8 COL F9 COM G0 COG Y3 COD G1 COK G2 CRI L7 CIV 1M HRV G3 CUB G4 CYP
2N CZE G7 DNK 1G DJI G9 DMA G8 DOM H1 ECU H2 EGY H3 SLV H4 GNQ 1J ERI 1H EST H5 ETH H7 FLK H6 FRO H8 FJI H9 FIN I0 FRA
I3 GUF I4 PYF 2C ATF I5 GAB I6 GMB 2Q GEO 2M DEU J0 GHA J1 GIB J3 GRC J4 GRL J5 GRD J6 GLP GU GUM J8 GTM Y7 GGY J9 GIN
S0 GNB K0 GUY K1 HTI K4 HMD X4 VAT K2 HND K3 HKG K5 HUN K6 ISL K7 IND K8 IDN K9 IRN L0 IRQ L2 IRL Y8 IMN L3 ISR L6 ITA
L8 JAM M0 JPN Y9 JEY M2 JOR 1P KAZ M3 KEN J2 KIR M4 PRK M5 KOR M6 KWT 1N KGZ M7 LAO 1R LVA M8 LBN M9 LSO N0 LBR N1 LBY
N2 LIE 1Q LTU N4 LUX N5 MAC 1U MKD N6 MDG N7 MWI N8 MYS N9 MDV O0 MLI O1 MLT 1T MHL O2 MTQ O3 MRT O4 MUS 2P MYT O5 MEX
1K FSM 1S MDA O9 MCO P0 MNG Z5 MNE P1 MSR P2 MAR P3 MOZ E1 MMR T6 NAM P5 NRU P6 NPL P7 NLD P8 ANT 1W NCL Q2 NZL Q3 NIC
Q4 NER Q5 NGA Q6 NIU Q7 NFK 1V MNP Q8 NOR P4 OMN R0 PAK 1Y PLW 1X PSE R1 PAN R2 PNG R4 PRY R5 PER R6 PHL R8 PCN R9 POL
S1 PRT PR PRI S3 QAT S4 REU S5 ROU 1Z RUS S6 RWA Z0 BLM U8 SHN U7 KNA U9 LCA Z1 MAF V0 SPM V1 VCT Y0 WSM S8 SMR S9 STP
T0 SAU T1 SEN Z2 SRB T2 SYC T8 SLE U0 SGP 2B SVK 2A SVN D7 SLB U1 SOM T3 ZAF 1L SGS U3 ESP F1 LKA V2 SDN V3 SUR L9 SJM
V6 SWZ V7 SWE V8 CHE V9 SYR F5 TWN 2D TJK W0 TZA W1 THA Z3 TLS W2 TGO W3 TKL W4 TON W5 TTO W6 TUN W8 TUR 2E TKM W7 TCA
2G TUV W9 UGA 2H UKR C0 ARE X0 GBR 2J UMI X3 URY 2K UZB 2L VUT X5 VEN Q1 VNM D8 VGB VI VIR X8 WLF U5 ESH T7 YEM Y4 ZMB
Y5 ZWE
""".split()
ISO3 = dict(zip(_CODES[::2], _CODES[1::2])) | {s: "USA" for s in US_STATES}


def codes(submission: dict) -> tuple[str, str]:
    """(business address, incorporation): SEC's codes in one company's submissions JSON."""
    a = (submission.get("addresses") or {}).get("business") or {}
    where = next((c for c in (a.get("countryCode"), a.get("stateOrCountry")) if (c or "").upper() in ISO3), "")
    return where.upper(), (submission.get("stateOfIncorporation") or "").upper()


def country(business: str, incorporated: str, foreign_filer: bool) -> str:
    """The ISO code, '' if SEC doesn't say."""
    b, i = ISO3.get(business, ""), ISO3.get(incorporated, "")
    if foreign_filer and b == "USA" and i:
        return i if i != "USA" else b
    return b or i
