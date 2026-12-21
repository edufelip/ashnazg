package dev.ashnazg.agent;

import java.util.function.Supplier;

/** Per-RPC evidence. Never infer acceptance from settling or retry on an exception. */
final class DispatchProgress {
    private DispatchOutcome observed = DispatchOutcome.NOT_ATTEMPTED;

    DispatchOutcome attempt(Supplier<DispatchOutcome> submit) {
        DispatchOutcome prior = observed;
        // Includes an interrupted or partially delivered pointer sequence.
        observed = DispatchOutcome.UNKNOWN;
        DispatchOutcome result = submit.get();
        observed = DispatchOutcome.combine(prior, result);
        return result;
    }

    DispatchOutcome outcome() { return observed; }
}
