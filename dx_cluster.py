import re


BANDS_KHZ = (
    ("160m", 1800.0, 2000.0),
    ("80m", 3500.0, 4000.0),
    ("60m", 5250.0, 5450.0),
    ("40m", 7000.0, 7300.0),
    ("30m", 10100.0, 10150.0),
    ("20m", 14000.0, 14350.0),
    ("17m", 18068.0, 18168.0),
    ("15m", 21000.0, 21450.0),
    ("12m", 24890.0, 24990.0),
    ("10m", 28000.0, 29700.0),
    ("6m", 50000.0, 54000.0),
    ("4m", 69000.0, 71000.0),
    ("2m", 144000.0, 148000.0),
    ("70cm", 420000.0, 450000.0),
    ("23cm", 1240000.0, 1300000.0),
)


COUNTRY_BY_PREFIX = (
    ("IA", "🇮🇹", "Italia"), ("IB", "🇮🇹", "Italia"),
    ("IC", "🇮🇹", "Italia"), ("ID", "🇮🇹", "Italia"),
    ("IE", "🇮🇹", "Italia"), ("IF", "🇮🇹", "Italia"),
    ("IG", "🇮🇹", "Italia"), ("IH", "🇮🇹", "Italia"),
    ("II", "🇮🇹", "Italia"), ("IJ", "🇮🇹", "Italia"),
    ("IK", "🇮🇹", "Italia"), ("IL", "🇮🇹", "Italia"),
    ("IM", "🇮🇹", "Italia"), ("IN", "🇮🇹", "Italia"),
    ("IO", "🇮🇹", "Italia"), ("IP", "🇮🇹", "Italia"),
    ("IQ", "🇮🇹", "Italia"), ("IR", "🇮🇹", "Italia"),
    ("IT", "🇮🇹", "Italia"), ("IU", "🇮🇹", "Italia"),
    ("IW", "🇮🇹", "Italia"), ("IX", "🇮🇹", "Italia"),
    ("IY", "🇮🇹", "Italia"), ("IZ", "🇮🇹", "Italia"),
    ("4X", "🇮🇱", "Israele"), ("5B", "🇨🇾", "Cipro"),
    ("9A", "🇭🇷", "Croazia"), ("9K", "🇰🇼", "Kuwait"),
    ("CX", "🇺🇾", "Uruguay"), ("CE", "🇨🇱", "Cile"),
    ("XQ", "🇨🇱", "Cile"), ("XR", "🇨🇱", "Cile"),
    ("CA", "🇨🇱", "Cile"), ("CB", "🇨🇱", "Cile"),
    ("CC", "🇨🇱", "Cile"), ("CD", "🇨🇱", "Cile"),
    ("FO", "🇵🇫", "Polinesia Francese"), ("KH0", "🇲🇵", "Isole Marianne"),
    ("KH2", "🇬🇺", "Guam"), ("KH6", "🇺🇸", "Hawaii"),
    ("KH7", "🇺🇸", "Hawaii"), ("KH8", "🇦🇸", "Samoa Americane"),
    ("VK9", "🇦🇺", "Australia"), ("ZL7", "🇳🇿", "Isole Chatham"),
    ("ZL8", "🇳🇿", "Isole Kermadec"), ("ZL9", "🇳🇿", "Isole Auckland"),
    ("FK", "🇳🇨", "Nuova Caledonia"), ("TX", "🇵🇫", "Polinesia Francese"),
    ("TY", "🇧🇯", "Benin"), ("TZ", "🇲🇱", "Mali"),
    ("TC", "🇹🇷", "Turchia"), ("TA", "🇹🇷", "Turchia"),
    ("TB", "🇹🇷", "Turchia"), ("TR", "🇬🇦", "Gabon"),
    ("TU", "🇨🇮", "Costa d'Avorio"), ("TN", "🇨🇬", "Congo"),
    ("TT", "🇹🇩", "Ciad"), ("TL", "🇨🇫", "Centrafrica"),
    ("TK", "🇨🇴", "Corsica"), ("TJ", "🇨🇲", "Camerun"),
    ("3A", "🇲🇨", "Monaco"),
    ("3B", "🇲🇺", "Mauritius"), ("3DA", "🇸🇿", "Eswatini"),
    ("3V", "🇹🇳", "Tunisia"), ("3X", "🇬🇳", "Guinea"),
    ("3Y", "🇳🇴", "Norvegia"), ("4J", "🇦🇿", "Azerbaijan"),
    ("4K", "🇦🇿", "Azerbaijan"), ("4L", "🇬🇪", "Georgia"),
    ("4S", "🇱🇰", "Sri Lanka"), ("4U", "🇺🇳", "Nazioni Unite"),
    ("5A", "🇱🇾", "Libia"), ("5H", "🇹🇿", "Tanzania"),
    ("5R", "🇲🇬", "Madagascar"), ("5T", "🇲🇷", "Mauritania"),
    ("5U", "🇳🇪", "Niger"), ("5V", "🇹🇬", "Togo"),
    ("5W", "🇼🇸", "Samoa"), ("5X", "🇺🇬", "Uganda"),
    ("5Y", "🇰🇪", "Kenya"), ("6W", "🇸🇳", "Senegal"),
    ("6Y", "🇯🇲", "Giamaica"), ("7O", "🇾🇪", "Yemen"),
    ("7P", "🇱🇸", "Lesotho"), ("7Q", "🇲🇼", "Malawi"),
    ("7X", "🇩🇿", "Algeria"), ("8P", "🇧🇧", "Barbados"),
    ("8Q", "🇲🇻", "Maldive"), ("8R", "🇬🇾", "Guyana"),
    ("9G", "🇬🇭", "Ghana"), ("9J", "🇿🇲", "Zambia"),
    ("9L", "🇸🇱", "Sierra Leone"), ("9M", "🇲🇾", "Malaysia"),
    ("9N", "🇳🇵", "Nepal"), ("9Q", "🇨🇩", "RD Congo"),
    ("9U", "🇧🇮", "Burundi"), ("9V", "🇸🇬", "Singapore"),
    ("9Y", "🇹🇹", "Trinidad e Tobago"),
    ("C3", "🇦🇩", "Andorra"), ("C5", "🇬🇲", "Gambia"),
    ("C6", "🇧🇸", "Bahamas"), ("C9", "🇲🇿", "Mozambico"),
    ("CN", "🇲🇦", "Marocco"), ("CP", "🇧🇴", "Bolivia"),
    ("CU", "🇦🇿", "Azzorre"), ("CW", "🇺🇾", "Uruguay"),
    ("CY", "🇨🇦", "Canada"), ("D2", "🇦🇴", "Angola"),
    ("D4", "🇨🇻", "Capo Verde"), ("D6", "🇰🇲", "Comore"),
    ("DA", "🇩🇪", "Germania"), ("DB", "🇩🇪", "Germania"),
    ("DC", "🇩🇪", "Germania"), ("DD", "🇩🇪", "Germania"),
    ("DE", "🇩🇪", "Germania"), ("DF", "🇩🇪", "Germania"),
    ("DG", "🇩🇪", "Germania"), ("DH", "🇩🇪", "Germania"),
    ("DJ", "🇩🇪", "Germania"), ("DK", "🇩🇪", "Germania"),
    ("DM", "🇩🇪", "Germania"), ("DN", "🇩🇪", "Germania"),
    ("DO", "🇩🇪", "Germania"), ("DP", "🇩🇪", "Germania"),
    ("DQ", "🇩🇪", "Germania"), ("DR", "🇩🇪", "Germania"),
    ("EA", "🇪🇸", "Spagna"), ("EB", "🇪🇸", "Spagna"),
    ("EC", "🇪🇸", "Spagna"), ("ED", "🇪🇸", "Spagna"),
    ("EE", "🇪🇸", "Spagna"), ("EF", "🇪🇸", "Spagna"),
    ("EG", "🇪🇸", "Spagna"), ("EH", "🇪🇸", "Spagna"),
    ("EK", "🇦🇲", "Armenia"), ("EL", "🇱🇷", "Liberia"),
    ("ER", "🇲🇩", "Moldavia"), ("ES", "🇪🇪", "Estonia"),
    ("ET", "🇪🇹", "Etiopia"), ("EU", "🇧🇾", "Bielorussia"),
    ("EX", "🇰🇬", "Kirghizistan"), ("EY", "🇹🇯", "Tagikistan"),
    ("EZ", "🇹🇲", "Turkmenistan"),
    ("F", "🇫🇷", "Francia"), ("FT", "🇷🇪", "Reunion"),
    ("G", "🇬🇧", "Regno Unito"), ("GD", "🇮🇲", "Isola di Man"),
    ("GI", "🇬🇧", "Irlanda del Nord"), ("GJ", "🇯🇪", "Jersey"),
    ("GM", "🇬🇧", "Scozia"), ("GU", "🇬🇬", "Guernsey"),
    ("GW", "🇬🇧", "Galles"),
    ("H4", "🇸🇧", "Isole Salomone"), ("H5", "🇲🇿", "Mozambico"),
    ("H8", "🇵🇦", "Panama"), ("H9", "🇵🇦", "Panama"),
    ("HC", "🇪🇨", "Ecuador"), ("HD", "🇪🇨", "Ecuador"),
    ("HE", "🇨🇭", "Svizzera"), ("HH", "🇭🇹", "Haiti"),
    ("HI", "🇩🇴", "Repubblica Dominicana"), ("HK", "🇨🇴", "Colombia"),
    ("HL", "🇰🇷", "Corea del Sud"), ("HP", "🇵🇦", "Panama"),
    ("HS", "🇹🇭", "Thailandia"), ("HV", "🇻🇦", "Città del Vaticano"),
    ("HZ", "🇸🇦", "Arabia Saudita"),
    ("I", "🇮🇹", "Italia"), ("IS", "🇮🇹", "Sardegna"),
    ("J2", "🇩🇯", "Gibuti"), ("J3", "🇬🇩", "Grenada"),
    ("J5", "🇬🇼", "Guinea-Bissau"), ("J6", "🇱🇨", "Saint Lucia"),
    ("J7", "🇩🇲", "Dominica"), ("J8", "🇻🇨", "Saint Vincent"),
    ("JA", "🇯🇵", "Giappone"), ("JB", "🇯🇵", "Giappone"),
    ("JC", "🇯🇵", "Giappone"), ("JD", "🇯🇵", "Giappone"),
    ("JE", "🇯🇵", "Giappone"), ("JF", "🇯🇵", "Giappone"),
    ("JG", "🇯🇵", "Giappone"), ("JH", "🇯🇵", "Giappone"),
    ("JI", "🇯🇵", "Giappone"), ("JJ", "🇯🇵", "Giappone"),
    ("JK", "🇯🇵", "Giappone"), ("JL", "🇯🇵", "Giappone"),
    ("JM", "🇯🇵", "Giappone"), ("JN", "🇯🇵", "Giappone"),
    ("JO", "🇯🇵", "Giappone"), ("JP", "🇯🇵", "Giappone"),
    ("JQ", "🇯🇵", "Giappone"), ("JR", "🇯🇵", "Giappone"),
    ("JS", "🇯🇵", "Giappone"),
    ("JY", "🇯🇴", "Giordania"),
    ("K", "🇺🇸", "Stati Uniti"), ("KG4", "🇺🇸", "Guantanamo Bay"),
    ("KL", "🇺🇸", "Alaska"), ("KP1", "🇺🇸", "Navassa"),
    ("KP2", "🇻🇮", "Isole Vergini"), ("KP4", "🇵🇷", "Portorico"),
    ("KP5", "🇺🇸", "Isole Vergini"), ("L1", "🇦🇷", "Argentina"),
    ("L2", "🇦🇷", "Argentina"), ("LA", "🇳🇴", "Norvegia"),
    ("LU", "🇦🇷", "Argentina"), ("LW", "🇦🇷", "Argentina"),
    ("LX", "🇱🇺", "Lussemburgo"), ("LY", "🇱🇹", "Lituania"),
    ("LZ", "🇧🇬", "Bulgaria"),
    ("OA", "🇵🇪", "Perù"), ("OB", "🇵🇪", "Perù"),
    ("OD", "🇱🇧", "Libano"), ("OE", "🇦🇹", "Austria"),
    ("OH", "🇫🇮", "Finlandia"), ("OJ", "🇫🇮", "Finlandia"),
    ("OK", "🇨🇿", "Cechia"), ("OL", "🇨🇿", "Cechia"),
    ("OM", "🇸🇰", "Slovacchia"), ("ON", "🇧🇪", "Belgio"),
    ("OQ", "🇧🇪", "Belgio"), ("OR", "🇧🇪", "Belgio"),
    ("OT", "🇧🇪", "Belgio"), ("OY", "🇫🇴", "Isole Faroe"),
    ("P4", "🇦🇼", "Aruba"), ("PA", "🇳🇱", "Paesi Bassi"),
    ("PB", "🇳🇱", "Paesi Bassi"), ("PD", "🇳🇱", "Paesi Bassi"),
    ("PE", "🇳🇱", "Paesi Bassi"), ("PF", "🇳🇱", "Paesi Bassi"),
    ("PG", "🇳🇱", "Paesi Bassi"), ("PH", "🇳🇱", "Paesi Bassi"),
    ("PI", "🇳🇱", "Paesi Bassi"), ("PJ", "🇳🇱", "Caraibi"),
    ("PY", "🇧🇷", "Brasile"), ("PZ", "🇸🇷", "Suriname"),
    ("S5", "🇸🇮", "Slovenia"), ("S7", "🇸🇨", "Seychelles"),
    ("S9", "🇸🇹", "São Tomé e Príncipe"), ("SA", "🇸🇪", "Svezia"),
    ("SM", "🇸🇪", "Svezia"), ("SN", "🇵🇱", "Polonia"),
    ("SP", "🇵🇱", "Polonia"), ("SQ", "🇵🇱", "Polonia"),
    ("SR", "🇵🇱", "Polonia"), ("SV", "🇬🇷", "Grecia"),
    ("SW", "🇬🇷", "Grecia"), ("SX", "🇬🇷", "Grecia"),
    ("SY", "🇬🇷", "Grecia"), ("SZ", "🇬🇷", "Grecia"),
    ("T2", "🇹🇻", "Tuvalu"), ("T3", "🇰🇮", "Kiribati"),
    ("T5", "🇸🇴", "Somalia"), ("T7", "🇸🇲", "San Marino"),
    ("T8", "🇵🇼", "Palau"), ("TF", "🇮🇸", "Islanda"),
    ("TM", "🇫🇷", "Francia"),
    ("TI", "🇨🇷", "Costa Rica"),
    ("R", "🇷🇺", "Russia"), ("UA", "🇷🇺", "Russia"),
    ("RA", "🇷🇺", "Russia"),
    ("UB", "🇷🇺", "Russia"), ("UC", "🇷🇺", "Russia"),
    ("UD", "🇷🇺", "Russia"), ("UE", "🇷🇺", "Russia"),
    ("UF", "🇷🇺", "Russia"), ("UG", "🇷🇺", "Russia"),
    ("UH", "🇷🇺", "Russia"), ("UI", "🇷🇺", "Russia"),
    ("UK", "🇺🇿", "Uzbekistan"), ("UM", "🇺🇦", "Ucraina"),
    ("UN", "🇰🇿", "Kazakhstan"), ("UR", "🇺🇦", "Ucraina"),
    ("UT", "🇺🇦", "Ucraina"), ("UU", "🇺🇦", "Ucraina"),
    ("UV", "🇺🇦", "Ucraina"), ("UW", "🇺🇦", "Ucraina"),
    ("UX", "🇺🇦", "Ucraina"), ("UY", "🇺🇦", "Ucraina"),
    ("UZ", "🇺🇦", "Ucraina"), ("V2", "🇦🇬", "Antigua e Barbuda"),
    ("V3", "🇧🇿", "Belize"), ("V4", "🇰🇳", "Saint Kitts e Nevis"),
    ("V5", "🇳🇦", "Namibia"), ("V6", "🇫🇲", "Micronesia"),
    ("V7", "🇲🇭", "Isole Marshall"), ("V8", "🇧🇳", "Brunei"),
    ("VE", "🇨🇦", "Canada"), ("VA", "🇨🇦", "Canada"),
    ("VK", "🇦🇺", "Australia"), ("VL", "🇦🇺", "Australia"),
    ("VP", "🇬🇧", "Regno Unito"), ("VR", "🇭🇰", "Hong Kong"),
    ("VU", "🇮🇳", "India"), ("W", "🇺🇸", "Stati Uniti"),
    ("XA", "🇲🇽", "Messico"), ("XB", "🇲🇽", "Messico"),
    ("XC", "🇲🇽", "Messico"), ("XD", "🇲🇽", "Messico"),
    ("XE", "🇲🇽", "Messico"), ("XF", "🇲🇽", "Messico"),
    ("XG", "🇲🇽", "Messico"), ("XT", "🇧🇫", "Burkina Faso"),
    ("XU", "🇰🇭", "Cambogia"), ("XV", "🇻🇳", "Vietnam"),
    ("YA", "🇦🇫", "Afghanistan"), ("YB", "🇮🇩", "Indonesia"),
    ("YC", "🇮🇩", "Indonesia"), ("YE", "🇮🇩", "Indonesia"),
    ("YI", "🇮🇶", "Iraq"), ("YJ", "🇻🇺", "Vanuatu"),
    ("YK", "🇸🇾", "Siria"), ("YL", "🇱🇻", "Lettonia"),
    ("YN", "🇳🇮", "Nicaragua"), ("YO", "🇷🇴", "Romania"),
    ("YP", "🇷🇴", "Romania"), ("YQ", "🇷🇴", "Romania"),
    ("YR", "🇷🇴", "Romania"), ("YS", "🇸🇻", "El Salvador"),
    ("YU", "🇷🇸", "Serbia"), ("YV", "🇻🇪", "Venezuela"),
    ("Z2", "🇿🇼", "Zimbabwe"), ("ZA", "🇦🇱", "Albania"),
    ("ZC", "🇬🇧", "Akrotiri"), ("ZD", "🇸🇭", "Sant'Elena"),
    ("ZF", "🇰🇾", "Isole Cayman"), ("ZJ", "🇬🇧", "Tristan da Cunha"),
    ("ZL", "🇳🇿", "Nuova Zelanda"), ("ZM", "🇳🇿", "Nuova Zelanda"),
    ("ZN", "🇬🇧", "Regno Unito"), ("ZP", "🇵🇾", "Paraguay"),
    ("ZS", "🇿🇦", "Sudafrica"), ("ZT", "🇿🇦", "Sudafrica"),
    ("ZU", "🇿🇦", "Sudafrica"),
    ("CO", "🇨🇺", "Cuba"),
    ("BV", "🇹🇼", "Taiwan"), ("B", "🇨🇳", "Cina"),
    ("A6", "🇦🇪", "Emirati Arabi"),
    ("SU", "🇪🇬", "Egitto"),
    ("A7", "🇶🇦", "Qatar"),
    ("DL", "🇩🇪", "Germania"), ("M", "🇬🇧", "Regno Unito"),
    ("A2", "🇧🇼", "Botswana"),
    ("CT", "🇵🇹", "Portogallo"),
    ("HB", "🇨🇭", "Svizzera"),
    ("OZ", "🇩🇰", "Danimarca"),
    ("EI", "🇮🇪", "Irlanda"),
    ("HA", "🇭🇺", "Ungheria"),
    ("E7", "🇧🇦", "Bosnia-Erzegovina"), ("4O", "🇲🇪", "Montenegro"),
    ("9H", "🇲🇹", "Malta"), ("5N", "🇳🇬", "Nigeria"),
    ("5Z", "🇰🇪", "Kenya"),
    ("S0", "🇪🇭", "Sahara Occidentale"),
    ("N", "🇺🇸", "Stati Uniti"),
)


def normalize_callsign(callsign):
    callsign = (callsign or "").strip().upper()
    return callsign if callsign else ""


def country_for_callsign(callsign):
    call = normalize_callsign(callsign)
    if not call:
        return "🏳️", "Sconosciuta"
    prefixes = sorted(COUNTRY_BY_PREFIX, key=lambda item: len(item[0]), reverse=True)
    components = call.split("/")
    matches = []
    for component in components:
        for prefix, flag, country in prefixes:
            if component.startswith(prefix):
                matches.append((len(component), flag, country))
                break
    if matches:
        _, flag, country = min(matches, key=lambda match: match[0])
        return flag, country
    return "🏳️", "Sconosciuta"


def band_for_frequency(freq_khz):
    if freq_khz is None:
        return "--"
    for band, low, high in BANDS_KHZ:
        if low <= freq_khz <= high:
            return band
    return "Altro"


def infer_mode(freq_khz, comment=""):
    text = (comment or "").upper()
    if re.search(r"\bFT4\b|FT4", text):
        return "FT4"
    if re.search(r"\bFT8\b|FT8", text):
        return "FT8"
    if re.search(r"\bCW\b|CWN", text):
        return "CW"
    if re.search(r"RTTY|RTTY|PSK|JS8|MSK|DIGI|DIGITAL", text):
        return "DIGI"
    if re.search(r"\bSSB\b|\bUSB\b|\bLSB\b|PHONE", text):
        if re.search(r"\bLSB\b", text):
            return "LSB"
        if re.search(r"\bUSB\b", text):
            return "USB"
        return "SSB"
    if re.search(r"\bFM\b", text):
        return "FM"
    if re.search(r"\bAM\b", text):
        return "AM"

    if freq_khz is not None:
        band = band_for_frequency(freq_khz)
        if band in ("160m", "80m", "40m"):
            if 7000 <= freq_khz < 7150 or 3500 <= freq_khz < 3800:
                return "LSB"
            if 1400 <= freq_khz < 2000:
                return "LSB"
        if band in ("20m", "17m", "15m", "12m", "10m"):
            if 14074 <= freq_khz <= 14099:
                return "FT8"
            if 21074 <= freq_khz <= 21099:
                return "FT8"
            if 28074 <= freq_khz <= 28099:
                return "FT8"
            if 1800 <= freq_khz < 2000:
                return "LSB"
            if 14000 <= freq_khz < 21000:
                return "USB"
        if band in ("2m", "70cm", "23cm", "6m", "4m"):
            return "FM"
        if 1800 <= freq_khz < 7300:
            return "CW"
        if 14000 <= freq_khz < 21450:
            return "CW"
    return "--"
