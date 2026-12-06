export type StyleCategory = "live" | "anim";

export interface StyleTemplate {
  id: string;
  category: StyleCategory;
  thumbnail: string;
}

export const STYLE_TEMPLATES: StyleTemplate[] = [
  { id: "live_cinematic_ancient", category: "live", thumbnail: "/style-thumbnails/cards/live_cinematic_ancient.webp" },
  { id: "live_zhang_yimou",       category: "live", thumbnail: "/style-thumbnails/cards/live_zhang_yimou.webp" },
  { id: "live_ancient_xianxia",   category: "live", thumbnail: "/style-thumbnails/cards/live_ancient_xianxia.webp" },
  { id: "live_premium_drama",     category: "live", thumbnail: "/style-thumbnails/cards/live_premium_drama.webp" },
  { id: "live_cinema",            category: "live", thumbnail: "/style-thumbnails/cards/live_cinema.webp" },
  { id: "live_spartan",           category: "live", thumbnail: "/style-thumbnails/cards/live_spartan.webp" },
  { id: "live_bladerunner",       category: "live", thumbnail: "/style-thumbnails/cards/live_bladerunner.webp" },
  { id: "live_got",               category: "live", thumbnail: "/style-thumbnails/cards/live_got.webp" },
  { id: "live_breaking_bad",      category: "live", thumbnail: "/style-thumbnails/cards/live_breaking_bad.webp" },
  { id: "live_kdrama",            category: "live", thumbnail: "/style-thumbnails/cards/live_kdrama.webp" },
  { id: "live_kurosawa",          category: "live", thumbnail: "/style-thumbnails/cards/live_kurosawa.webp" },
  { id: "live_nolan",             category: "live", thumbnail: "/style-thumbnails/cards/live_nolan.webp" },
  { id: "live_tarantino",         category: "live", thumbnail: "/style-thumbnails/cards/live_tarantino.webp" },
  { id: "live_lynch",             category: "live", thumbnail: "/style-thumbnails/cards/live_lynch.webp" },
  { id: "live_anderson",          category: "live", thumbnail: "/style-thumbnails/cards/live_anderson.webp" },
  { id: "live_wong",              category: "live", thumbnail: "/style-thumbnails/cards/live_wong.webp" },
  { id: "live_shaw",              category: "live", thumbnail: "/style-thumbnails/cards/live_shaw.webp" },
  { id: "live_cyberpunk",         category: "live", thumbnail: "/style-thumbnails/cards/live_cyberpunk.webp" },
  { id: "anim_3d_cg",             category: "anim", thumbnail: "/style-thumbnails/cards/anim_3d_cg.webp" },
  { id: "anim_cn_3d",             category: "anim", thumbnail: "/style-thumbnails/cards/anim_cn_3d.webp" },
  { id: "anim_kyoto",             category: "anim", thumbnail: "/style-thumbnails/cards/anim_kyoto.webp" },
  { id: "anim_arcane",            category: "anim", thumbnail: "/style-thumbnails/cards/anim_arcane.webp" },
  { id: "anim_us_3d",             category: "anim", thumbnail: "/style-thumbnails/cards/anim_us_3d.webp" },
  { id: "anim_ink_wushan",        category: "anim", thumbnail: "/style-thumbnails/cards/anim_ink_wushan.webp" },
  { id: "anim_ink_papercut",      category: "anim", thumbnail: "/style-thumbnails/cards/anim_ink_papercut.webp" },
  { id: "anim_felt",              category: "anim", thumbnail: "/style-thumbnails/cards/anim_felt.webp" },
  { id: "anim_clay",              category: "anim", thumbnail: "/style-thumbnails/cards/anim_clay.webp" },
  { id: "anim_jp_horror",         category: "anim", thumbnail: "/style-thumbnails/cards/anim_jp_horror.webp" },
  { id: "anim_kr_webtoon",        category: "anim", thumbnail: "/style-thumbnails/cards/anim_kr_webtoon.webp" },
  { id: "anim_zzz",               category: "anim", thumbnail: "/style-thumbnails/cards/anim_zzz.webp" },
  { id: "anim_ghibli",            category: "anim", thumbnail: "/style-thumbnails/cards/anim_ghibli.webp" },
  { id: "anim_demon_slayer",      category: "anim", thumbnail: "/style-thumbnails/cards/anim_demon_slayer.webp" },
  { id: "anim_cyberpunk",         category: "anim", thumbnail: "/style-thumbnails/cards/anim_cyberpunk.webp" },
  { id: "anim_bloodborne",        category: "anim", thumbnail: "/style-thumbnails/cards/anim_bloodborne.webp" },
  { id: "anim_itojunji",          category: "anim", thumbnail: "/style-thumbnails/cards/anim_itojunji.webp" },
  { id: "anim_90s_retro",         category: "anim", thumbnail: "/style-thumbnails/cards/anim_90s_retro.webp" },
];

export const DEFAULT_TEMPLATE_ID = "live_premium_drama";

export function getTemplatesByCategory(cat: StyleCategory): StyleTemplate[] {
  return STYLE_TEMPLATES.filter((t) => t.category === cat);
}

let thumbnailsWarmed = false;

export function warmStyleThumbnails(): void {
  if (thumbnailsWarmed || typeof Image === "undefined") return;
  thumbnailsWarmed = true;
  for (const template of STYLE_TEMPLATES) {
    const img = new Image();
    img.decoding = "async";
    img.src = template.thumbnail;
  }
}
