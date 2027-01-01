# ADR-056: Compressed Decoder Made While the Image Is Built

- **Status:** Accepted for the R&D Space; not a production authorization (`OQ-018` remains open)
- **Date:** 2027-01-01
- **Deciders:** SSRA Assist engineering
- **Reversal Cost:** Low. The build packs one other file, and the server and the start script name it.
- **Linked Open Questions:** `OQ-008`, `OQ-018`
- **References:** [ADR-039](./0039-orpheus-3b-multilingual-gguf-primary-cpu-tts.md), [ADR-050](./0050-uncompressed-decoder-for-the-second-voice.md), whose choice of the decoder file this record replaces

---

## 1. Problem Statement

The second voice has 34 s for a reply. With the uncompressed decoder (ADR-050) the demo needed 25 to 33 s for a reply of 340 characters. After one deployment a reply hit the limit, and the check failed.

Each step of the decoder reads all its weights, 244 MB. The memory of two processors limits the speed, so fewer bytes make it faster. The two compressed files of the publisher say wrong words (ADR-050): one has 4 bits for a weight, the other one scale for a whole layer.

ONNX Runtime can also store weights in 8 bits with a scale for each block of 32 (`MatMulNBits`). The publisher has no file in that form.

## 2. Options Considered

**Error.** Each decoder got the same inputs and the same random numbers for the six pieces of the 340-character text. The table shows how far the sound (mel values) is from that of the uncompressed decoder. Another draw of random numbers alone changes it by 0.091.

| Decoder | Size | Error |
|---|---|---|
| Uncompressed (ADR-050) | 244 MB | 0 |
| 4 bits, from the publisher | 43 MB | 0.208 |
| 8 bits, blocks of 128, all layers | 73 MB | 0.127 |
| 8 bits, blocks of 32, all layers | 80 MB | 0.082 |
| 8 bits, blocks of 128, first and last layers uncompressed | 77 MB | 0.012 |
| **8 bits, blocks of 32, first and last layers uncompressed** | **83 MB** | **0.007** |

The first and last layers are six small ones. They caused nine tenths of the error.

**Clarity.** Fifteen sentences about taxes were spoken six times with each decoder, and the recogniser of ADR-050 wrote down what it heard: ten sentences from the tests for ADR-050, and five new ones with dates, an amount, rates and three negations. A take is right when every word that matters is right.

| Decoder | Right |
|---|---|
| Uncompressed | 90 of 90 |
| 8 bits, chosen form | 90 of 90 |

In four pieces of the 340-character text, every amount and the day were right too (19 takes uncompressed, 20 takes with 8 bits).

**Speed.** Two threads on two processor cores of a laptop (i7-1355U), five rounds, one after the other in changing order. The load was about 6 of its 12 processors, with other programs running.

| | Step | 340 characters, median | Longest |
|---|---|---|---|
| Uncompressed decoder, as in ADR-050 | 12.3 ms | 19.7 s | 23.0 s |
| This decision | 6.9 ms | 12.9 s | 16.1 s |

In three earlier rounds, with a load of 10 to 16 and without the comma of section 3, it was 27.7 s and 23.7 s, because two of the three replies with the new decoder needed a second draw.

About 4 to 7 s of each reply go to the vocoder, which did not change.

1. Keep the uncompressed decoder and raise the limit. Not chosen: a caller would wait longer, and the whole chain has 40 s.
2. Two pieces of a text at once. Not chosen: it gained 13 %.
3. Symmetric blocks, without a zero point. Not chosen: not faster, and the error is a little larger.
4. The same weights without `accuracy_level=4`. Not chosen: 53 to 84 ms for a step.
5. **8 bits in blocks of 32, with the first and last layers uncompressed.** Chosen.

## 3. Decision

- The image build makes `decoder_model_merged_blockwise_int8.onnx` from the pinned uncompressed file with `services/tts-speecht5/quantize_decoder.py`. No model is uploaded anywhere.
- `services/tts-speecht5/quantize-requirements.txt` pins the tools with hashes. They stay in the build stage. ONNX Runtime has the version that later reads the file.
- The build checks the hash of the downloaded file and the hash of the result. The same file came out of each run, also with another version of `protobuf`. ONNX Runtime rounds here in plain steps: where a fused multiply-add would give another weight, it was never used. So the file does not depend on the processor of the build computer, as long as it is x86-64.
- The uncompressed decoder is no longer in the image. The encoder, the vocoder and the limit of 34 s stay. The second draw of ADR-050 stays too.
- A piece of text that is cut within a clause now ends with a comma (`split_tts_chunks`). Without one, the model often went on: "are due by day, by day". In the piece of the 340-character text that stops there, 6 of 35 takes passed the step limit with the new decoder and 3 of 19 with the uncompressed one. Each costs a second draw, and if that one fails too, the reply is lost. With the comma, 0 of 56 takes did, and 0 of 126 over all pieces.

## 4. Consequences

- The demo needed 25 to 33 s for 340 characters. **Measured on the demo after the deployment (2027-01-01):** the same text took 12.4 to 16.3 s in ten requests, one after the other. After the next deployment, which did not change the voice, it took 17.0 to 20.4 s in 24 requests. With the way there and back it was 14.8 to 27.1 s. Why the two differ is not known. Hugging Face may have given the Space another computer.
- The image gets 161 MB smaller. The voice needs about 440 MB of memory instead of 740 MB.
- The image build needs the package index of Python for one more stage.
- A new version of ONNX Runtime can write another file. Then the build stops until somebody compares the voice again and changes the hash.
- The processor of the demo is not known. The error was as small (0.007) on a processor without the instructions for 8-bit sums (AVX-VNNI), which a test program hid from ONNX Runtime. A step then took 13.3 ms instead of 20.3 ms. AVX-512 was not tested.
- These are measurements with an automatic listener and English sentences on one computer. They are no word error rate for a launch (OQ-008).

## 5. Confirmation

- `services/voice/tests/test_local_speecht5_tts.py`: the image, the start script and the server name the same files, and a piece that is cut within a clause ends with a comma.
- `tools/verify_supply_chain_and_signatures.py`: the hashes of both files, and the same ONNX Runtime for making and reading the file.
- The image build stops if the hash of the result differs.
- `tools/run_call_receptionist_hf_regression.py`: the check after each deployment, which lets the demo speak and listens to it.

To go back, pack `onnx/decoder_model_merged.onnx` again and name it in the server and the start script.
