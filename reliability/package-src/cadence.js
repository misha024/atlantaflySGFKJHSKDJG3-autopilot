// Quantiles at 2.5%, 7.5%, ..., 97.5% of 66,024 human intervals at 60 Hz.
// Source: https://github.com/ahstat/flapmmo/blob/master/data/1csv/20140302_flappylog.csv
// Use players with 15+ distinct attempts in the 75th–95th percentiles by
// median run length. Keep runs lasting 1,100+ frames and trim start/end taps.
const PLAYER_INTERVALS = [26, 33, 35, 36, 36, 37, 38, 38, 39, 39, 40, 40, 41, 42, 42, 43, 45, 47, 49, 54];
const FLAP_TIME_SCALE = (-2 * IMPULSE / (G * TICK) - .005 / TICK) / 40;
const COMFORT_INTERVAL = 26;
const SHORT_CORRECTION_INTERVAL = 19;

function preferredFlapInterval(pipes, y, frame) {
    const approaching = pipes.find(([x]) => x >= 23);
    const midpoint = approaching ? (approaching[1] + approaching[2]) / 2 : y;
    // Sample once per observed flap and hold the preference across replans.
    const key = Math.imul(frame + 1, 0x9e3779b1) ^ Math.round(midpoint * 8);
    const sample = PLAYER_INTERVALS[((key ^ (key >>> 16)) >>> 0) % PLAYER_INTERVALS.length];
    const intendedHeight = approaching ? midpoint + (approaching[2] - approaching[1]) / 5 : y;
    const adjustment = Math.max(-6, Math.min(6, Math.round((intendedHeight - y) / 24)));
    return Math.round(sample * FLAP_TIME_SCALE) + adjustment;
}

function chooseCadence(room, bestStep, bestRoom, firstStep, lastStep, firstDelay, spread, preferredStep) {
    const minimumRoom = Math.min(bestRoom, Math.max(4, bestRoom * .55));
    let step = bestStep;
    let clearance = bestRoom;
    let error = Math.abs(step - preferredStep);
    for (let candidate = firstStep; candidate <= lastStep; candidate++) {
        const distance = Math.abs(candidate - preferredStep);
        if (distance > error) continue;
        const start = candidate + firstDelay;
        let worst = room[start];
        for (let d = 1; d <= spread; d++) worst = Math.min(worst, room[start + d]);
        if (worst < minimumRoom || (distance === error && worst <= clearance)) continue;
        step = candidate;
        clearance = worst;
        error = distance;
    }
    return {step, clearance};
}
