import React from 'react';
import {AbsoluteFill, interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';

export const HookCard: React.FC = () => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();

  const namePop = spring({frame: frame - 3, fps, config: {damping: 12, stiffness: 160}});
  const kickerIn = interpolate(frame, [0, 12], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const kickerY = interpolate(frame, [0, 12], [60, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const barIn = interpolate(frame, [13, 25], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const subIn = interpolate(frame, [16, 28], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const subY = interpolate(frame, [16, 28], [40, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const punch =
    frame >= 60 && frame < 66
      ? 1.06
      : frame >= 66 && frame < 75
        ? interpolate(frame, [66, 75], [1.06, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'})
        : 1;

  return (
    <AbsoluteFill style={{backgroundColor: '#0a0a0f', fontFamily: 'Montserrat, Arial, sans-serif'}}>
      <AbsoluteFill
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          background:
            'radial-gradient(circle at 50% 42%, rgba(255,51,85,0.28) 0%, rgba(255,51,85,0) 55%)',
        }}
      >
        <div style={{display: 'flex', flexDirection: 'column', alignItems: 'center', textAlign: 'center'}}>
          <div style={{color: '#ffffff', fontSize: 54, fontWeight: 800, letterSpacing: 10, opacity: kickerIn, transform: `translateY(${kickerY}px)`}}>
            Who is
          </div>
          <div
            style={{
              color: '#ff3355',
              fontSize: 210,
              fontWeight: 900,
              lineHeight: 1.05,
              textTransform: 'uppercase',
              opacity: Math.min(1, namePop * 1.5),
              transform: `scale(${0.6 + 0.4 * namePop * punch})`,
            }}
          >
            Gojo?
          </div>
          <div style={{width: 420, height: 14, marginTop: 36, backgroundColor: '#ff3355', borderRadius: 7, opacity: barIn, transform: `scaleX(${barIn})`}} />
          <div style={{marginTop: 44, color: '#ffffff', fontSize: 40, fontWeight: 800, letterSpacing: 6, textTransform: 'uppercase', opacity: subIn, transform: `translateY(${subY}px)`}}>
            Explained in 20 seconds
          </div>
        </div>
      </AbsoluteFill>
    </AbsoluteFill>
  );
};
