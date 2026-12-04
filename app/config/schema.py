"""Every setting the app understands, with its default, type and allowed values.

Read by: config/validation.py (checks the TOML files against this list).
Why it exists: one place lists every setting, so a typo in the TOML file gets a
plain-English error instead of a crash somewhere deep in the app.

Each entry: "key": (default, type, rule)
  rule is None, a (min, max) tuple for numbers, or a list of allowed values.
"""

MODEL_NAMES = [
    "deepseek-flash",         # DeepSeek's fast, cheap model: chats, calls, safety checks, memory
    "deepseek-v4-pro",        # DeepSeek's stronger model: the care plan
    "gemini-3.8-flash",       # Google's most capable Flash model: Sarah's conversation
    "gemini-3.5-flash-lite",  # fastest and cheapest: background safety checks and memory
    "gemini-3.1-pro-preview", # deepest reasoning (preview), slower
    "gemini-4-argon",         # flagship
]

SCHEMA = {
    "ai": {
        "provider": ("deepseek", str, ["deepseek", "openai_compatible", "gemini"]),
        "base_url": ("", str, None),
        "json_mode": (True, bool, None),
        "chat_model": ("deepseek-flash", str, None),
        "flag_model": ("deepseek-flash", str, None),
        "care_plan_model": ("deepseek-v4-pro", str, None),
        "summary_model": ("deepseek-flash", str, None),
        "call_model": ("deepseek-flash", str, None),
        "memory_model": ("deepseek-flash", str, None),
        "conversation_style": ("natural", str, ["natural", "scripted"]),
        "sarah_tone": ("casual", str, ["casual", "friendly", "professional"]),
        "call_reply_max_sentences": (3, int, (1, 6)),
        "chat_reply_max_sentences": (4, int, (1, 8)),
        "casual_topic_bridges": (True, bool, None),
        "keywords_file": ("data/keywords.json", str, None),
        "instructions_folder": ("ai_instructions", str, None),
        "thinking_level": ("off", str, ["off", "low", "medium", "high"]),
        "care_plan_thinking": ("off", str, ["off", "low", "high"]),
        "max_tokens": (2048, int, (100, 8000)),
        "temperature": (0.7, float, (0.0, 2.0)),
        "safety_temperature": (0.2, float, (0.0, 2.0)),
        "timeout_seconds": (20, int, (3, 120)),
        "retries": (1, int, (0, 3)),
        "demo_mode": (False, bool, None),
        "ai_safety_layer_enabled": (True, bool, None),
        "deidentify_before_ai": (True, bool, None),
        "api_key_env_var": ("DEEPSEEK_API_KEY", str, None),
        "api_key": ("", str, None),  # old way (pillway_config.local.toml); the key now goes in API_KEY.txt
    },
    "safety": {
        "blood_sugar_low": (3.9, float, (1.0, 10.0)),
        "blood_sugar_high": (14.0, float, (7.0, 40.0)),
        "blood_sugar_very_high": (20.0, float, (8.0, 50.0)),
        "bp_systolic_urgent": (180, int, (120, 260)),
        "bp_diastolic_urgent": (110, int, (70, 160)),
        "bp_systolic_watch": (160, int, (110, 250)),
        "bp_diastolic_watch": (100, int, (60, 150)),
        "bp_systolic_low": (90, int, (60, 120)),
        "missed_check_in_days": (2, int, (1, 30)),
        "buzzwords_file": ("data/buzzwords.json", str, None),
        "questions_file": ("data/questions.json", str, None),
    },
    "pharmacist": {
        "pharmacist_review_required": (True, bool, None),
        "default_filter": ("All", str, ["All", "ACTIVE", "WATCHING"]),
        "default_sort": ("Needs attention", str, ["Needs attention", "Name"]),
        "default_view": ("comfortable", str, ["comfortable", "compact"]),
        "alert_method": ("dashboard", str, ["dashboard"]),
        "active_window_seconds": (180, int, (10, 3600)),
        "demo_username": ("pharmacist", str, None),
        "demo_password": ("demo", str, None),
    },
    "ui": {
        "toast_seconds": (2.5, float, (0.5, 30.0)),
        "call_notice_seconds": (6.0, float, (1.0, 60.0)),
        "animations": (True, bool, None),
        "animation_speed": (1.0, float, (0.25, 3.0)),
        "chat_message_animation": (True, bool, None),
        "hover_lift": (True, bool, None),
        "hover_lift_pixels": (2.0, float, (0.0, 8.0)),
        "smooth_scrolling": (True, bool, None),
    },
    "patient": {
        "default_language": ("en", str, ["en", "fr"]),
        "read_aloud": (True, bool, None),
        "voice_input": (True, bool, None),
        "text_size": (1.0, float, (0.8, 1.6)),
        "quick_replies": (True, bool, None),
        "max_questions_per_check_in": (10, int, (1, 20)),
        "demo_username": ("maria", str, None),
        "demo_password": ("demo", str, None),
    },
    "french": {
        "show_translation_review_status": (True, bool, None),
        "french_strings_file": ("data/french_strings.json", str, None),
    },
    "call": {
        "call_enabled": (True, bool, None),
        "speech_to_text_engine": ("auto", str, ["auto", "whisper", "vosk", "windows", "none"]),
        "whisper_model": ("small", str, ["tiny", "base", "small", "medium", "large-v3-turbo"]),
        "whisper_preview_model": ("base", str, ["", "tiny", "base", "small"]),
        "whisper_no_speech_threshold": (0.6, float, (0.1, 1.0)),
        "silence_notice_seconds": (8.0, float, (2.0, 60.0)),
        "microphone_device": ("", str, None),
        "listening_mode": ("continuous", str, ["hold_to_talk", "continuous"]),
        "voice_meter_sensitivity": (1.0, float, (0.1, 5.0)),
        "sarah_voice": ("", str, None),
        "sarah_speech_rate": (165, int, (80, 300)),
        "voice_engine": ("deepseek", str, ["deepseek", "microsoft", "computer"]),
        "filler_after_seconds": (4.0, float, (1.0, 30.0)),
        "echo_tail_seconds": (0.8, float, (0.2, 5.0)),
        "end_of_speech_seconds": (0.5, float, (0.3, 2.0)),
        "early_guess_seconds": (0.2, float, (0.1, 1.0)),
        "speech_detection_sensitivity": (1.0, float, (0.3, 3.0)),
        "min_speech_seconds": (0.3, float, (0.1, 2.0)),
        "max_sentence_seconds": (20.0, float, (5.0, 60.0)),
        "whisper_english_model": (True, bool, None),
        "whisper_beam_size": (3, int, (1, 5)),
        "whisper_extra_words": ([], list, None),
        "pause_between_topics_seconds": (0.45, float, (0.0, 2.0)),
        "interrupt_enabled": (True, bool, None),
        "interrupt_sensitivity": (1.0, float, (0.3, 3.0)),
        "interrupt_after_seconds": (0.35, float, (0.1, 2.0)),
        "live_captions": (True, bool, None),
        "caption_words_per_second": (2.7, float, (1.0, 6.0)),
        "captions_follow_voice": (True, bool, None),
        "call_starts_check_in": (True, bool, None),
        "never_flip_yes_no": (True, bool, None),
        "live_transcript": (True, bool, None),
        "live_transcript_every_seconds": (0.6, float, (0.3, 3.0)),
        "deepseek_voice": ("stella", str, ["stella", "tide"]),
        "natural_voice": (True, bool, None),
        "natural_voice_en": ("en-US-AvaMultilingualNeural", str, None),
        "natural_voice_fr": ("fr-CA-SylvieNeural", str, None),
        "natural_voice_rate": ("+6%", str, None),
        "natural_voice_pitch": ("+8Hz", str, None),
    },
    "check_ins": {
        "daily_check_in_time": ("19:00", str, None),
        "weekly_summary_day": ("Sunday", str, [
            "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]),
        "weekly_summary_time": ("18:00", str, None),
        "quiet_hours_start": ("21:30", str, None),
        "quiet_hours_end": ("08:00", str, None),
        "reminders_opt_in_default": (False, bool, None),
        "check_in_messages_file": ("data/check_in_messages.json", str, None),
        "resume_unfinished_check_in": (True, bool, None),
    },
    "branding": {
        "app_name": ("Pillway", str, None),
        "assistant_name": ("Sarah", str, None),
        "pharmacy_name": ("Pillway", str, None),
        "navy": ("#060725", str, "colour"),
        "navy_dark": ("#060725", str, "colour"),
        "red": ("#e3432a", str, "colour"),
        "text_dark": ("#2c2d46", str, "colour"),
        "text_muted": ("#6a6a7c", str, "colour"),
        "border": ("#dcdce1", str, "colour"),
        "logo_path": ("", str, None),
    },
    "demo": {
        "seed_patients_file": ("data/seed_patients.json", str, None),
        "visible_patients": (["maria"], list, None),
        "fake_watch_data": (True, bool, None),
        "plans_per_month": (100, int, (1, 100000)),
        "follow_ups_per_plan": (6, int, (1, 50)),
        "minutes_per_follow_up_low": (10, int, (1, 120)),
        "minutes_per_follow_up_high": (15, int, (1, 120)),
    },
    "storage": {
        "data_folder": ("", str, None),
    },
    "dev": {
        "dev_mode": (False, bool, None),
        "debug_logs": (True, bool, None),
    },
}

# Settings that are risky to change; --check-config warns about them.
UNSAFE_WHEN = {
    ("pharmacist", "pharmacist_review_required"): (False, "pharmacist review is OFF: care plans go to patients without approval"),
    ("ai", "ai_safety_layer_enabled"): (False, "the AI safety layer (layer 2) is OFF: only hard-coded rules check messages"),
    ("ai", "deidentify_before_ai"): (False, "de-identification is OFF: names and contact details would be sent to the AI"),
    ("ai", "demo_mode"): (True, "demo mode is ON: replies are scripted, not real AI"),
}
