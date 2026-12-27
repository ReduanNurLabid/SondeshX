import React, { useState } from 'react';
import { CapsuleStory } from '../../types';
import { ReelPreview } from './ReelPreview';
import { SceneStudio } from './SceneStudio';

/** Reels in the Studio: the scene design, and the earlier one that automatic Reels still use. */
export const ReelStudio: React.FC<{ stories: CapsuleStory[]; initialStoryId?: string | null }> = (props) => {
  const [design, setDesign] = useState<'scenes' | 'classic'>('scenes');
  return (
    <div className="space-y-3">
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 flex flex-wrap items-center gap-3">
        <h2 className="font-serif text-lg font-bold text-primary">Reels</h2>
        <div className="flex border border-primary" role="group" aria-label="Reel design">
          {([['scenes', 'New design'], ['classic', 'Earlier design']] as const).map(([k, name]) => (
            <button key={k} onClick={() => setDesign(k)} aria-pressed={design === k}
              className={`px-3 py-1.5 font-sans text-xs font-bold cursor-pointer ${design === k ? 'bg-primary text-background' : 'text-primary'}`}>{name}</button>
          ))}
        </div>
        {design === 'classic' && <span className="font-sans text-xs text-on-surface-variant">Automatic Reels use this design.</span>}
      </div>
      {design === 'scenes'
        ? <section className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8"><SceneStudio {...props} /></section>
        : <ReelPreview {...props} />}
    </div>
  );
};
