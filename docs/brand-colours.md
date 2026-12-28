# OURPINCODE colours

Use orange `#F2541B` and navy `#192338` as the platform's brand colours on every web page. Shared tokens and component overrides live in `static/css/brand-theme.css`; include them through `templates/includes/brand_theme.html` for standalone layouts.

Render the wordmark through `templates/includes/brand_wordmark.html`: OUR and CODE are orange; PIN and .com are navy. Dark surfaces use a light backing behind the wordmark so those exact colours remain readable. Keep the original logo image alongside the wordmark.

Use orange with navy text for primary actions, or navy with white text for secondary actions. White, cream and neutral grey are supporting surfaces. Semantic success/error states and photographs retain their meaning. New components should reuse the shared tokens instead of introducing blue or purple brand accents.

When changing theme assets, update their cache version. Verify public, sign-in, profile, business, community, quiz and admin pages on mobile and desktop, including dark mode and the welcome intro.
