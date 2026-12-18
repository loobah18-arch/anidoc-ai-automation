import React from 'react';
import {Composition} from 'remotion';
import {EffectsDemo} from './EffectsDemo';

export const RemotionRoot: React.FC = () => {
  return (
    <>
      <Composition id="EffectsDemo" component={EffectsDemo} durationInFrames={240} fps={30} width={1080} height={1300} />
    </>
  );
};
