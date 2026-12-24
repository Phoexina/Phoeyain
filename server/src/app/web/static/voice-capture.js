class VoicePcmCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.block = new Int16Array(512);
    this.used = 0;
  }

  process(inputs) {
    const input = inputs[0]?.[0];
    if (!input) return true;
    for (const sample of input) {
      this.block[this.used++] = Math.max(-32768, Math.min(32767, Math.round(sample * 32768)));
      if (this.used === this.block.length) {
        this.port.postMessage(this.block.buffer, [this.block.buffer]);
        this.block = new Int16Array(512);
        this.used = 0;
      }
    }
    return true;
  }
}

registerProcessor('voice-pcm-capture', VoicePcmCapture);
