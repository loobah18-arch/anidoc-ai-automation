import React from 'react';
import {Composition} from 'remotion';
import {HookCard} from './HookCard';

export const RemotionRoot: React.FC = () => {
  return (
    <>
      <Composition id="HookCard" component={HookCard} durationInFrames={90} fps={30} width={1080} height={1300} />
    </>
  );
};
