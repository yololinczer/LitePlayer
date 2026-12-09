# UserCommand and effect contract v1

A command is an immutable fact that an action was requested. It is not a guarantee that the action happened and is not a taste label. Its event ID identifies the fact; command ID identifies correlation across resulting state changes. IDs are stable UUIDs, never reused.

Required command vocabulary is the `CommandType` enum: PLAY, PAUSE, RESUME, NEXT, PREVIOUS, STOP, SEEK, QUEUE_ADD/REMOVE/MOVE, PLAY_NEXT, CLEAR_QUEUE, SHUFFLE_CHANGE, REPEAT_CHANGE, LIKE, UNLIKE, NOT_NOW, LESS_LIKE_THIS, NEVER_RECOMMEND, PRIVATE_SESSION_CHANGE and LEARNING_SCOPE_CHANGE. `value_json` preserves exact requested mode, queue movement or scope; target anchor, requested seek position, queue revision and superseded command are independent fields. Explicit dislike, if introduced, needs an explicit fact/schema extension; never synthesize it from NEXT.

Origin records UI, keyboard, media key, remote, external remote, system, autoplay, recommendation surface, queue engine, provider or unknown. Surface attribution is separate. External user remote actions preserve the initiating provenance; an execution-device command record provides local effect correlation. A bare system NEXT cannot establish a user skip.

For verified user-next evidence require: matching command ID, NEXT type, user origin, exact targeted playback instance, execution device, USER_NEXT end, and no conflicting technical cause. Parent timestamps or proximity cannot substitute. `verified_user_next` tests these necessary local conditions; a later OutcomeBuilder additionally checks the full technical/gap stream, scope, burst and causal ambiguity.

The dispatcher captures the target instance/revision when accepting the command. Never attach a command to whichever instance happens to be current when an asynchronous callback fires. Forwarded remote commands need explicit execution records and provenance; they are not matched across devices by clock time.

Commands may be rejected, superseded, delayed, or produce several effects. Only each effect's explicit correlation proves that effect. Superseding a request does not erase a prior actual effect; an unexecuted command has no synthetic PlaybackEnded. PLAY replacing an active track may prove USER_REPLACED; STOP proves USER_STOP. Failed NEXT followed by a network failure proves neither skip nor dislike. An end lacking required evidence uses UNATTRIBUTED/UNKNOWN or the known technical reason until a versioned derived interpretation is possible. Raw records are not rewritten after references arrive.

LIKE/UNLIKE commands record intent; committed library mutations record result. Likewise queue request vs committed queue revision. OutcomeBuilder must avoid double counting the command and its mutation as two independent preferences.
