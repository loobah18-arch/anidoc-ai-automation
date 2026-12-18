import React from 'react';
import {AbsoluteFill, OffthreadVideo, Sequence, interpolate, spring, staticFile, useCurrentFrame, useVideoConfig} from 'remotion';

const range = (f: number, a: number, b: number) =>
  interpolate(f, [a, b], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
const easeOutCubic = (t: number) => 1 - Math.pow(1 - t, 3);
const easeInCubic = (t: number) => t * t * t;
// 0 before start, 1 at peak, back to 0 at end
const pulse = (f: number, start: number, peak: number, end: number) =>
  f < start ? 0 : f < peak ? interpolate(f, [start, peak], [0, 1]) : interpolate(f, [peak, end], [1, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});

const ShotA: React.FC = () => {
  const f = useCurrentFrame(); // 0..77 (0-2.6s)
  const push = interpolate(f, [0, 66], [1, 1.12], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const out = easeInCubic(range(f, 66, 78));
  return (
    <div style={{position: 'absolute', inset: 0, opacity: 1 - out, transform: `translateX(${-378 * out}px) scale(${push * (1 + 0.2 * out)})`}}>
      <OffthreadVideo src={staticFile('shot-a.mp4')} style={{width: '100%', height: '100%', objectFit: 'cover'}} />
    </div>
  );
};

const ShotB: React.FC = () => {
  const f = useCurrentFrame(); // local 0..89 (global 2.2-5.2s)
  const enter = easeOutCubic(range(f, 0, 12));
  const out = easeInCubic(range(f, 78, 90));
  const punch = pulse(f, 36, 40, 47); // global 3.4s
  const shake = f >= 36 && f < 47 ? ((f - 36) % 2 === 0 ? 8 : -8) * (1 - (f - 36) / 11) : 0;
  const scale = (1.3 - 0.3 * enter) * (1 + 0.1 * punch) * (1 + 0.28 * out);
  const x = 378 * (1 - enter) - 324 * out + shake;
  return (
    <div style={{position: 'absolute', inset: 0, opacity: enter * (1 - out), transform: `translateX(${x}px) scale(${scale})`}}>
      <OffthreadVideo src={staticFile('shot-b.mp4')} style={{width: '100%', height: '100%', objectFit: 'cover'}} />
    </div>
  );
};

const ShotC: React.FC = () => {
  const f = useCurrentFrame(); // local 0..95 (global 4.8-8.0s)
  const enter = easeOutCubic(range(f, 0, 12));
  const push = interpolate(f, [12, 63], [1, 1.09], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const punch = pulse(f, 63, 68, 76); // global 6.9s
  const scale = (1.25 - 0.25 * enter) * push * (1 + 0.08 * punch);
  return (
    <div style={{position: 'absolute', inset: 0, opacity: enter, transform: `translateX(${324 * (1 - enter)}px) scale(${scale})`}}>
      <OffthreadVideo src={staticFile('shot-c.mp4')} style={{width: '100%', height: '100%', objectFit: 'cover'}} />
    </div>
  );
};

const shadow = '0 6px 0 rgba(0,0,0,0.55), 0 0 34px rgba(0,0,0,0.65)';
const base: React.CSSProperties = {fontFamily: 'Montserrat, Arial, sans-serif', width: '100%', textAlign: 'center'};

export const EffectsDemo: React.FC = () => {
  const f = useCurrentFrame();
  const {fps} = useVideoConfig();

  const pop = (start: number) => spring({frame: f - start, fps, config: {damping: 12, stiffness: 170}});
  const hookWord = (start: number): React.CSSProperties => {
    const s = pop(start);
    const fadeOut = 1 - range(f, 60, 66);
    return {opacity: Math.min(1, s * 1.5) * fadeOut, transform: `scale(${0.4 + 0.6 * s}) translateY(${40 * (1 - s)}px)`};
  };
  const captionWord = (start: number): React.CSSProperties => {
    const s = pop(start);
    const fadeOut = 1 - range(f, 136, 144);
    return {display: 'inline-block', opacity: Math.min(1, s * 1.5) * fadeOut, transform: `translateY(${70 * (1 - s)}px) scale(${1.4 - 0.4 * s})`};
  };
  const nameS = pop(162); // 5.4s
  const namePunch = pulse(f, 207, 212, 220); // 6.9s
  const barIn = range(f, 173, 183);
  const subS = pop(179); // ~5.95s

  return (
    <AbsoluteFill style={{backgroundColor: '#000', ...base}}>
      <ShotA />
      <Sequence from={66} durationInFrames={90}>
        <ShotB />
      </Sequence>
      <Sequence from={144} durationInFrames={96}>
        <ShotC />
      </Sequence>

      {f < 66 && (
        <div style={{position: 'absolute', top: 104, color: '#fff', fontWeight: 900, textTransform: 'uppercase', textShadow: shadow, ...base}}>
          <div style={{fontSize: 168, lineHeight: 1, ...hookWord(8)}}>Wait</div>
          <div style={{fontSize: 80, letterSpacing: 8, lineHeight: 1.15, ...hookWord(17)}}>for the</div>
          <div style={{fontSize: 168, lineHeight: 1, color: '#ff3355', ...hookWord(26)}}>Drop</div>
        </div>
      )}

      {f >= 78 && f < 144 && (
        <div style={{position: 'absolute', bottom: 150, color: '#fff', fontWeight: 900, textTransform: 'uppercase', textShadow: shadow, ...base}}>
          <span style={{fontSize: 96, margin: '0 10px', ...captionWord(86)}}>This</span>
          <span style={{fontSize: 96, margin: '0 10px', color: '#ff3355', ...captionWord(96)}}>hits</span>
          <span style={{fontSize: 96, margin: '0 10px', ...captionWord(105)}}>different</span>
        </div>
      )}

      {f >= 156 && (
        <div style={{position: 'absolute', top: '44%', transform: 'translateY(-50%)', textShadow: shadow, ...base}}>
          <div
            style={{
              color: '#ff3355',
              fontSize: 215,
              fontWeight: 900,
              lineHeight: 1.05,
              textTransform: 'uppercase',
              opacity: Math.min(1, nameS * 1.5),
              transform: `scale(${(0.5 + 0.5 * nameS) * (1 + 0.06 * namePunch)})`,
            }}
          >
            Gojo?
          </div>
          <div style={{width: 420, height: 14, margin: '30px auto 0', backgroundColor: '#ff3355', borderRadius: 7, opacity: barIn, transform: `scaleX(${barIn})`}} />
          <div
            style={{
              marginTop: 36,
              color: '#fff',
              fontSize: 42,
              fontWeight: 800,
              letterSpacing: 6,
              textTransform: 'uppercase',
              opacity: Math.min(1, subS * 1.5),
              transform: `translateY(${30 * (1 - subS)}px)`,
            }}
          >
            Explained in 20 seconds
          </div>
        </div>
      )}
    </AbsoluteFill>
  );
};
