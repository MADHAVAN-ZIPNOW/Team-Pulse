

def test_groq_reads_the_recording_with_the_team_words_and_reports_tamil(monkeypatch, tmp_path):
    import httpx
    from app.services import voice_stt

    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    seen = {}

    def fake_post(url, headers=None, data=None, files=None, timeout=None):
        seen.update(data=data, headers=headers)
        return httpx.Response(200, json={"language": "tamil", "text": "Lawyer AI-la oru PBI create pannu", "segments": [{"text": "Lawyer AI-la oru PBI create pannu", "no_speech_prob": 0.01, "compression_ratio": 1.1}]},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    f = tmp_path / "a.webm"
    f.write_bytes(b"x" * 5000)
    assert voice_stt.available() is True
    out = voice_stt.transcribe_file(str(f))
    assert out == {"text": "Lawyer AI-la oru PBI create pannu", "language": "ta"}
    assert "Lawyer AI" in seen["data"]["prompt"] and seen["data"]["model"] == "whisper-large-v3" and "gsk_test" not in str(seen["data"])


def test_groq_silence_is_nothing_said(monkeypatch, tmp_path):
    import httpx
    from app.services import voice_stt

    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    monkeypatch.setattr(httpx, "post", lambda *a, **k: httpx.Response(200, json={"language": "english", "text": "Thank you.", "segments": []}, request=httpx.Request("POST", "http://x")))
    f = tmp_path / "a.webm"
    f.write_bytes(b"x" * 5000)
    assert voice_stt.transcribe_file(str(f))["text"] == ""
