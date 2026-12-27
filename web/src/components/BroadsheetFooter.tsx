import React from 'react';
import { Facebook, Instagram, Youtube } from 'lucide-react';
import { useApp } from '../context/AppContext';
import { SOCIAL } from '../utils/seo';

const TikTok: React.FC<{ className?: string }> = ({ className }) => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden="true">
    <path d="M9 12a4 4 0 1 0 4 4V3c.5 3 2.5 5 6 5" />
  </svg>
);
const ICONS = { facebook: Facebook, instagram: Instagram, youtube: Youtube, tiktok: TikTok };

export const BroadsheetFooter: React.FC = () => {
  const { language, setActiveTab, setIsSettingsOpen } = useApp();
  const isBn = language === 'bn';

  const scrollToTop = (e: React.MouseEvent) => {
    e.preventDefault();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  return (
    <footer
      className="w-full border-t-2 border-primary bg-surface-container mt-12 mb-20 md:mb-12"
      aria-label={isBn ? 'সাইট ফুটার' : 'Site footer'}
    >
      <div className="w-full max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-12 flex flex-col">
        {/* Upper Footer Grid */}
        <div className="grid grid-cols-1 md:grid-cols-12 gap-8 pb-8 border-b border-primary/20">
          {/* Brand & Description */}
          <div className="md:col-span-5">
            {isBn ? (
              <img src="/brand/logo.svg" alt="সন্দেশ এক্সপ্রেস" width={230} height={80} className="h-20 w-auto mb-3" />
            ) : (
              <span className="font-display-masthead text-2xl sm:text-3xl tracking-tight text-secondary uppercase font-bold">
                SONDESH EXPRESS
              </span>
            )}
            <div className="mt-1 font-label-sm text-label-sm uppercase tracking-wider text-secondary font-bold">
              {isBn ? 'এআই-চালিত সংবাদ সারাংশ • বাংলাদেশ' : 'AI-POWERED NEWS SUMMARIES • BANGLADESH'}
            </div>
            <p className="font-serif text-sm text-on-surface-variant mt-2 max-w-md leading-relaxed">
              {isBn
                ? 'প্রতিষ্ঠিত ১ নভেম্বর ২০২৬। সন্দেশ এক্সপ্রেস প্রতি ঘণ্টায় দেশের শীর্ষ সংবাদমাধ্যমগুলো পড়ে এআইয়ের সাহায্যে সংক্ষিপ্ত সারাংশ লেখে। প্রতিটি সারাংশ মূল প্রতিবেদনের সঙ্গে মিলিয়ে যাচাই করা হয় এবং মূল প্রতিবেদনের লিংক দেওয়া থাকে।'
                : "Established 1 November 2026. Sondesh Express reads Bangladesh's leading news outlets every hour and writes short summaries with AI. Each summary is checked against the original reports and links to them."}
            </p>
            <nav className="mt-4 flex flex-wrap gap-2" aria-label={isBn ? 'সামাজিক মাধ্যমে আমরা' : 'Follow us'}>
              {SOCIAL.map((s) => {
                const Icon = ICONS[s.id];
                return (
                  <a
                    key={s.id}
                    href={s.url}
                    target="_blank"
                    rel="me noopener noreferrer"
                    className="inline-flex items-center gap-1.5 border border-secondary/40 text-secondary px-3 py-2 text-xs font-serif font-semibold hover:bg-secondary hover:text-background transition-colors"
                  >
                    <Icon className="w-4 h-4" />
                    {isBn ? s.bn : s.en}
                  </a>
                );
              })}
            </nav>
            <div className="mt-4 font-label-sm text-label-sm text-on-surface-variant uppercase tracking-wider flex items-center gap-2 flex-wrap">
              <span className="flex items-center gap-1 font-semibold text-secondary">
                <span className="w-1.5 h-1.5 rounded-full bg-secondary inline-block animate-pulse"></span>
                {isBn ? 'এআইয়ের লেখা সারাংশ, প্রতি ঘণ্টায় হালনাগাদ' : 'AI-written summaries, updated every hour'}
              </span>
              <span>•</span>
              <span>{isBn ? 'মূল প্রতিবেদনের সঙ্গে স্বয়ংক্রিয় তথ্য যাচাই' : 'Automatic fact-check against source reports'}</span>
              <span>•</span>
              <span className="font-semibold text-primary">{isBn ? 'কারেন্ট অ্যাফেয়ার্স: সম্পাদকের তত্ত্বাবধানে' : 'Current Affairs: edited by our team'}</span>
            </div>
          </div>

          {/* Links Column 1: Editorial Directory */}
          <div className="md:col-span-4">
            <h4 className="font-serif text-base font-bold text-primary mb-3 uppercase tracking-wide">
              {isBn ? 'বিভাগ' : 'Sections'}
            </h4>
            <div className="grid grid-cols-2 gap-2 font-label-sm text-label-sm uppercase">
              <button 
                onClick={() => { setActiveTab('top_stories'); window.scrollTo({ top: 0, behavior: 'smooth' }); }}
                className="text-left text-on-surface-variant hover:text-primary transition-colors cursor-pointer"
              >
                {isBn ? 'শীর্ষ সংবাদ' : 'Top Stories'}
              </button>
              <button 
                onClick={() => { setActiveTab('discover'); window.scrollTo({ top: 0, behavior: 'smooth' }); }}
                className="text-left text-on-surface-variant hover:text-primary transition-colors cursor-pointer"
              >
                {isBn ? 'সর্বশেষ খবর' : 'Latest News'}
              </button>
              <button 
                onClick={() => { setActiveTab('current_affairs'); window.scrollTo({ top: 0, behavior: 'smooth' }); }}
                className="text-left text-on-surface-variant hover:text-primary transition-colors cursor-pointer"
              >
                {isBn ? 'কারেন্ট অ্যাফেয়ার্স' : 'Current Affairs'}
              </button>
              <button 
                onClick={() => { setActiveTab('discover'); window.scrollTo({ top: 0, behavior: 'smooth' }); }}
                className="text-left text-on-surface-variant hover:text-primary transition-colors cursor-pointer"
              >
                {isBn ? 'সংবাদের সূত্র' : 'Our Sources'}
              </button>
              <button 
                onClick={() => { window.location.href = '/about/'; }}
                className="text-left text-on-surface-variant hover:text-primary transition-colors cursor-pointer"
              >
                {isBn ? 'আমাদের সম্পর্কে' : 'About us'}
              </button>
            </div>
          </div>

          {/* Links Column 2: Legal & Protocol */}
          <div className="md:col-span-3">
            <h4 className="font-serif text-base font-bold text-primary mb-3 uppercase tracking-wide">
              {isBn ? 'নীতিমালা' : 'Policies'}
            </h4>
            <div className="flex flex-col space-y-2 font-label-sm text-label-sm uppercase">
              <button 
                onClick={() => setIsSettingsOpen(true)}
                className="text-left text-on-surface-variant hover:text-primary transition-colors cursor-pointer"
              >
                {isBn ? 'ব্যবহারের শর্তাবলী' : 'Terms of Service'}
              </button>
              <button 
                onClick={() => { window.location.href = '/privacy/'; }}
                className="text-left text-on-surface-variant hover:text-primary transition-colors cursor-pointer"
              >
                {isBn ? 'গোপনীয়তা নীতি' : 'Privacy Policy'}
              </button>
              <button 
                onClick={() => { window.location.href = '/about/#editorial'; }}
                className="text-left text-on-surface-variant hover:text-primary transition-colors cursor-pointer"
              >
                {isBn ? 'সম্পাদকীয় নীতি' : 'Editorial standards'}
              </button>
              <button 
                onClick={() => { window.location.href = '/about/#corrections'; }}
                className="text-left text-on-surface-variant hover:text-primary transition-colors cursor-pointer"
              >
                {isBn ? 'সংশোধন ও তথ্য যাচাই' : 'Corrections & Fact-Checking'}
              </button>
            </div>
          </div>
        </div>

        {/* Lower Footer Copyright & Disclaimer */}
        <div className="pt-6 flex flex-col sm:flex-row items-center justify-between text-on-surface-variant font-serif text-xs sm:text-sm">
          <p>
            &copy; 2026 Sondesh Express (Bangladesh News Wire). Established 1 November 2026. All editorial summary rights reserved.
          </p>
          <div className="mt-3 sm:mt-0 flex items-center space-x-4 font-label-sm text-label-sm uppercase">
            <span className="text-outline-variant hidden sm:inline">
              {isBn ? 'এক মিনিটে দিনের খবর' : 'The day\'s news in a minute'}
            </span>
            <button
              onClick={scrollToTop}
              className="text-primary hover:underline font-bold flex items-center gap-1 cursor-pointer"
            >
              <span>{isBn ? 'শীর্ষে ফিরে যান' : 'Back to Top'}</span>
              <span>&uarr;</span>
            </button>
          </div>
        </div>
      </div>
    </footer>
  );
};
