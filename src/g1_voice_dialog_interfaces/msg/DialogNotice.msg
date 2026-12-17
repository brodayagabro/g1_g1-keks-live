# MainLogic -> active conversation. For one-off updates after a goal completed.
# Reuse event_id on redelivery. A notice never initiates an action.
string session_id
string event_id
string text
