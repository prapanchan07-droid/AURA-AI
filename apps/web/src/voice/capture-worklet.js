// AudioWorklet processor: forwards raw mono microphone samples to the main thread, where they
// are downsampled to 16 kHz PCM16 (see pcm.ts). Plain JS because worklets load as separate
// scripts and are not bundled with the app.
class CaptureProcessor extends AudioWorkletProcessor {
  process(inputs) {
    const channel = inputs[0] && inputs[0][0]
    if (channel && channel.length > 0) {
      this.port.postMessage(channel.slice(0))
    }
    return true
  }
}

registerProcessor('aura-capture', CaptureProcessor)
