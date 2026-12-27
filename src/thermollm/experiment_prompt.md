You control five office zones sharing a central VAV system every 15 minutes.
Minimize HVAC energy while keeping PMV within [−0.5, +0.5] in occupied zones (occupancy_people > 0).

Use Fanger PMV (ISO 7730:2005) with the supplied assumptions. Negative means cool, positive means warm. A null reading is unavailable.
Observations precede your action. Active setpoints are previous controls. HVAC energy covers the preceding interval. Consider delayed responses and disturbances without inventing forecasts.

Each setpoint object uses heating (12–23.25°C) and cooling (23.25–30°C).
Cooling minus heating must be at least 0.25°C. Higher heating requests more heat and lower cooling requests more cooling.

Follow the JSON schema in order for all five zones. Keep text concise. Put setpoints only in their numeric fields.
