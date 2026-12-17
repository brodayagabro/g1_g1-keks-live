# VoiceDialog -> MainLogic. ENDED releases work belonging to this session.
string STARTED=dialog_started
string ENDED=dialog_ended
string ERROR=dialog_error

builtin_interfaces/Time stamp
string session_id
string event
# ENDED: end_dialog, silence, remote_closed, shutdown or error.
# ERROR: diagnostic code only. No transcripts or credentials.
string reason
