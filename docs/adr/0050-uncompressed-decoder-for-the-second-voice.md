# ADR-050: Uncompressed Decoder for the Second Voice

- **Status:** Accepted for the R&D Space; not a production authorization (`OQ-018` remains open). The choice of the decoder file is superseded by [ADR-056](./0056-compressed-decoder-made-while-the-image-is-built.md); the second draw stays.
- **Date:** 2026-12-31
- **Deciders:** SSRA Assist engineering
- **Reversal Cost:** Low. The model file has a pinned revision and hash, and nothing else depends on it.
- **Linked Open Questions:** `OQ-008`, `OQ-018`
- **References:** [ADR-039](./0039-orpheus-3b-multilingual-gguf-primary-cpu-tts.md), whose Amendment 2 chose the 4-bit decoder

---

## 1. Problem Statement

SpeechT5 is the second voice of the public demo. It speaks nearly every full sentence there, because Orpheus is too slow on two processors. After two deployments in a row the speech check heard wrong words: "15th" as "50th day", and "filed annually" as "far far less". A wrong word in a deadline misleads a taxpayer.

The same sentence gives a different recording each time, because the model draws random numbers. The recogniser hears one recording the same way each time. So the fault is in the voice, and not in the recogniser.

## 2. Options Considered

Five sentences about taxes were spoken six times with each pair of files. A public English recogniser (`Systran/faster-whisper-small.en`) wrote down what it heard. A take counts as right when every word that matters is right.

| Encoder | Decoder | Right |
|---|---|---|
| 8 bits | 4 bits (`decoder_model_merged_q4.onnx`, until now) | 23 of 30 |
| 8 bits | 8 bits | 0 of 30 |
| 8 bits | **Uncompressed (`decoder_model_merged.onnx`)** | **30 of 30** |
| Uncompressed | Uncompressed | 30 of 30 |

A second run used five other sentences and ended at its time limit, so it has no totals. The 4-bit decoder again turned "15th" into "50th" and lost words. The uncompressed one was misheard in one sentence only, where the first word "The" was missing each time.

1. Keep the 4-bit decoder and loosen the check. Not chosen: the check is right, and callers hear the same recordings.
2. The 8-bit decoder. Not chosen: hardly any sentence can be understood.
3. **The uncompressed decoder (FP32) with the 8-bit encoder.** Chosen.
4. Uncompress the encoder too. Not chosen: it was not heard better.

ADR-039 compared the 4-bit decoder with an 8-bit one only.

## 3. Decision

- `space-rd` packs `onnx/decoder_model_merged.onnx` of the same pinned repository and revision instead of `decoder_model_merged_q4.onnx`. The encoder stays at 8 bits, and the vocoder does not change.
- The check after a deployment stays as strict as it was.
- If a piece of text does not end within its step limit, the voice speaks that piece once more. If the second draw does not end either, the request fails as before.

## 4. Consequences

- The image grows by about 200 MB, and the voice needs about as much more memory.
- The uncompressed decoder is slower. In three rounds, one take after the other, it needed 19, 14 and 19 ms for a step, and the 4-bit one 13, 8 and 15 ms. A text of 340 characters took 24 and 30 s instead of 22 and 23 s, with two threads on a busy computer. The demo needed 14 to 15 s for that text with the 4-bit decoder. The check after the deployment measures the time there.
- **Measured on the demo after the deployment (2027-01-01):** the same text took 25 to 33 s in six requests, so a longer one can pass the limit of 34 s and fail. Each step reads the whole decoder (244 MB) from memory. Two pieces at the same time, on one thread each, were only 13 % faster on a test computer. Shorter waits need a voice that sends each piece when it is ready. The chat page is not affected, because it reads aloud with the browser.
- The voice still draws random numbers, so two recordings of a sentence still differ. Some draws do not end in time: 1 of 28 pieces with the uncompressed decoder. One such piece used to cost the whole reply, and a reply has about four pieces. This stopped the check after one deployment with the 4-bit decoder.
- A second draw takes up to 6 s more on the test computer. The time limit of 34 s for the whole text stays.
- These are measurements with an automatic listener and English sentences on one computer. They are no word error rate for a launch (OQ-008).

## 5. Confirmation

- `services/voice/tests/test_local_speecht5_tts.py`: the image, the start script and the server name the same files, and a piece that does not end is spoken once more, but not twice.
- `tools/verify_supply_chain_and_signatures.py`: the pinned revision and hash.
- `tools/run_call_receptionist_hf_regression.py`: the check after each deployment, which lets the demo speak and listens to it.
