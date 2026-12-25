// Settings for the sign-up pages. Fill these in after you set up Supabase and
// Ko-fi (see SUBSCRIBERS.md). Until supabaseUrl is set, the form runs in
// preview mode and sends nothing.
//
// The anon / publishable key is SAFE to put here. The database only lets it
// call subscribe, confirm_preview, confirm and unsubscribe. NEVER put the
// service_role / secret key in this file.
window.JSA_CONFIG = {
  brand: "Low Noise",

  supabaseUrl: "",       // e.g. "https://abcdxyz.supabase.co"
  supabaseAnonKey: "",   // Project Settings > API Keys > anon / publishable

  // Optional support links. Leave a link empty to hide its button.
  coffeeUrl: "",         // e.g. "https://ko-fi.com/yourname"
  monthlyUrl: "",        // e.g. your Ko-fi membership link for £1 a month

  contactEmail: "",      // shown on the privacy page
  makerName: "",         // your first name, signs the "Why I made this" note
};
