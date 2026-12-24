"""Transparent current-condition retrieval heuristics, not a thermal model."""
from dataclasses import dataclass
from calendar import isleap
from datetime import datetime, timezone, timedelta
from math import sin, cos, radians, pi, isfinite

@dataclass(frozen=True)
class RetrievalConfig:
    solar_threshold: float = 100.0  # W/m2, direct normal radiation
    outdoor_gap: float = 3.0       # deg C
    neighbor_gap: float = 1.0
    damper_high: float = 0.9
    setpoint_gap: float = 0.5
    max_packets_per_zone: int = 5
    max_context_bytes: int = 80000

    def __post_init__(self):
        if self.max_packets_per_zone < 0 or self.max_context_bytes <= 0:
            raise ValueError("Invalid retrieval budget")
        for value in (self.solar_threshold, self.outdoor_gap, self.neighbor_gap,
                      self.damper_high, self.setpoint_gap):
            if not isfinite(value) or value <= 0:
                raise ValueError("Thresholds must be finite and positive")

def number(value):
    """Unknown or nonnumeric values remain unknown, not zero."""
    if isinstance(value, bool):
        return None
    try:
        x = float(value)
        return x if isfinite(x) else None
    except (ValueError, TypeError):
        return None

def solar_vector(timestamp, latitude, longitude, utc_offset):
    """Approximate sun direction (east,north,up), using local standard time.
    No weather forecast or shading calculation. Returns None if unavailable.
    """
    if timestamp is None or any(v is None for v in (latitude, longitude, utc_offset)):
        return None
    if isinstance(timestamp, str):
        timestamp = datetime.fromisoformat(timestamp)
    if timestamp.tzinfo is not None:
        timestamp = timestamp.astimezone(timezone(timedelta(hours=utc_offset)))
    hour = timestamp.hour + timestamp.minute/60 + timestamp.second/3600
    gamma = 2*pi/(366 if isleap(timestamp.year) else 365)*(timestamp.timetuple().tm_yday-1+(hour-12)/24)
    eq = 229.18*(0.000075+0.001868*cos(gamma)-0.032077*sin(gamma)
                 -0.014615*cos(2*gamma)-0.040849*sin(2*gamma))
    dec = (0.006918-0.399912*cos(gamma)+0.070257*sin(gamma)
           -0.006758*cos(2*gamma)+0.000907*sin(2*gamma)
           -0.002697*cos(3*gamma)+0.00148*sin(3*gamma))
    h = radians((hour*60+eq+4*longitude-60*utc_offset)/4-180)
    lat = radians(latitude)
    return (-cos(dec)*sin(h), cos(lat)*sin(dec)-sin(lat)*cos(dec)*cos(h),
            sin(lat)*sin(dec)+cos(lat)*cos(dec)*cos(h))

def assess(family, facts, zone, weather, neighbor, sun, cfg):
    """Return priority and explicit observed/derived signals; no causal labels."""
    t, outside = number(zone.get("temperature")), number(weather.get("outdoor_temperature"))
    gap = None if t is None or outside is None else outside-t
    occ, pmv = number(zone.get("occupancy")), number(zone.get("pmv"))
    discomfort = occ is not None and occ > 0 and pmv is not None and abs(pmv)>0.5
    signals, reasons = {}, []
    score = 1.0
    if family == "solar":
        rad = number(weather.get("direct_solar_radiation"))
        normal = [number(facts.get(k)) for k in ("normalX","normalY","normalZ")]
        incidence = None if sun is None or any(x is None for x in normal) else (
            max(0., sum(a*b for a,b in zip(sun,normal))) if sun[2]>0 else 0.)
        signals = {"direct_solar_W_m2":rad,"unshaded_incidence_cosine":incidence}
        if rad is not None and rad >= cfg.solar_threshold and (incidence is None or incidence>0):
            score += 4 + (2*incidence if incidence is not None else 0)
            reasons.append("current direct solar; orientation prioritized when known")
        elif incidence == 0:
            score = 0.5
        score += min(1., (number(facts.get("apertureAreaM2")) or 0)/10)
    elif family == "envelope":
        # Ground is not at outdoor dry-bulb temperature.
        if facts.get("boundaryCondition") == "Outdoors":
            signals["outdoor_minus_zone_C"] = gap
            if gap is not None and abs(gap)>=cfg.outdoor_gap:
                score += 4 + min(2., abs(gap)/10)
                reasons.append("current outdoor/zone temperature difference")
        else:
            reasons.append("ground boundary; ground temperature unknown")
    elif family == "interzone":
        nt = number(neighbor.get("temperature"))
        delta = None if t is None or nt is None else nt-t
        signals["neighbor_minus_zone_C"] = delta
        signals["shared_area_m2"] = number(facts.get("areaM2"))
        if delta is not None and abs(delta)>=cfg.neighbor_gap:
            score += 4 + min(2., abs(delta)/5) + min(1., (signals["shared_area_m2"] or 0)/30)
            reasons.append("observed temperature difference across graph interface")
    elif family == "internal_gains":
        signals["occupancy"] = occ
        if occ is not None and occ>0:
            score += 3
            reasons.append("observed occupancy; design gains are not measured gains")
    elif family == "air_exchange":
        wind = number(weather.get("wind_speed"))
        signals = {"outdoor_minus_zone_C":gap,"wind_speed_m_s":wind,"occupancy":occ}
        if gap is not None and abs(gap)>=cfg.outdoor_gap:
            score += 3
            reasons.append("outdoor temperature difference; infiltration and ventilation design")
        if wind is not None and wind>0:
            score += min(1.,wind/5)
        if occ is not None and occ>0:
            score += 1
    elif family == "hvac":
        damper = number(zone.get("damper"))
        h,c = number(zone.get("hsp")),number(zone.get("csp"))
        excess = None if t is None or h is None or c is None else max(h-t,t-c,0)
        signals = {"damper":damper,"setpoint_excess_C":excess,"occupied_pmv_violation":discomfort}
        if damper is not None and damper>=cfg.damper_high:
            score += 4
            reasons.append("high observed damper position; capacity not inferred")
        if excess is not None and excess>=cfg.setpoint_gap:
            score += 3
            reasons.append("observed temperature outside active setpoints")
        if discomfort:
            score += 7
            reasons.append("occupied comfort violation")
        score += 1
    elif family == "thermal_storage":
        score += 1
        if gap is not None and abs(gap)>=cfg.outdoor_gap:
            score += 2
        reasons.append("construction layers relevant to thermal inertia; lag not inferred")
    return round(score,4), signals, reasons or ["static physical pathway; no current trigger"]
