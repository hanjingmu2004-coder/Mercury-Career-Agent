export interface Usage {
  input: number;
  output: number;
}

export class UsageTracker {
  private input = 0;
  private output = 0;
  private measured = 0;
  private unreported = 0;

  record(usage?: Usage) {
    if (!usage) {
      this.unreported++;
      return;
    }
    this.measured++;
    this.input += usage.input;
    this.output += usage.output;
  }

  report() {
    return { inputTokens: this.input, outputTokens: this.output, measuredRequests: this.measured,
      unreportedRequests: this.unreported };
  }
}
