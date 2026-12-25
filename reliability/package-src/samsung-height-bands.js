    function heightBands(margin, spread, phase) {
        const bands = bandsBySpread[spread];
        if (cachedMargins[spread] === margin) return bands;
        cachedMargins[spread] = margin;
        bands[HORIZON].length = 0;
        for (let i = HORIZON - 1; i >= 0; i--) {
            const result = bands[i];
            const flightPhase = (phase + i) % 3;
            const render = flightAtRender[flightPhase];
            const physics = flightAtPhysics[flightPhase];
            let lower = MIN_FLAP_Y;
            let upper = 760;
            let bestLo = Infinity;
            let bestHi = -Infinity;
            for (let n = 1; i + n <= HORIZON; n++) {
                const k = i + n;
                const index = k * ANGLE_COUNT + flapAngle[n];
                lower = Math.max(lower, low[index] + margin - render[n]);
                upper = Math.min(upper, high[index] - margin - render[n]);
                if (lower > upper) break;
                let a = lower;
                let b = upper;
                if (k !== HORIZON) {
                    if (n < 4 + spread) continue;
                    for (let d = 0; d <= spread && a <= b; d++) {
                        const band = bands[k - d];
                        if (!band.length) {
                            a = Infinity;
                            break;
                        }
                        a = Math.max(a, band[0] - physics[n - d]);
                        b = Math.min(b, band[1] - physics[n - d]);
                    }
                }
                if (a > b) continue;
                // Merge overlapping intervals and retain the wider one when disjoint.
                if (a <= bestHi && b >= bestLo) {
                    bestLo = Math.min(bestLo, a);
                    bestHi = Math.max(bestHi, b);
                } else if (b - a > bestHi - bestLo) {
                    bestLo = a;
                    bestHi = b;
                }
            }
            if (bestLo <= bestHi) {
                result[0] = bestLo;
                result[1] = bestHi;
            } else {
                result.length = 0;
            }
        }
        return bands;
    }
