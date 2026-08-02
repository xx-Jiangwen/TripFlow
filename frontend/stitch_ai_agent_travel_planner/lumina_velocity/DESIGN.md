---
name: Lumina Velocity
colors:
  surface: '#f7f9fb'
  surface-dim: '#d8dadc'
  surface-bright: '#f7f9fb'
  surface-container-lowest: '#ffffff'
  surface-container-low: '#f2f4f6'
  surface-container: '#eceef0'
  surface-container-high: '#e6e8ea'
  surface-container-highest: '#e0e3e5'
  on-surface: '#191c1e'
  on-surface-variant: '#43474d'
  inverse-surface: '#2d3133'
  inverse-on-surface: '#eff1f3'
  outline: '#74777e'
  outline-variant: '#c4c6ce'
  surface-tint: '#49607e'
  primary: '#000f22'
  on-primary: '#ffffff'
  primary-container: '#0a2540'
  on-primary-container: '#768dad'
  inverse-primary: '#b0c8eb'
  secondary: '#00677e'
  on-secondary: '#ffffff'
  secondary-container: '#00d2fd'
  on-secondary-container: '#005669'
  tertiary: '#000f22'
  on-tertiary: '#ffffff'
  tertiary-container: '#142538'
  on-tertiary-container: '#7c8ca4'
  error: '#ba1a1a'
  on-error: '#ffffff'
  error-container: '#ffdad6'
  on-error-container: '#93000a'
  primary-fixed: '#d2e4ff'
  primary-fixed-dim: '#b0c8eb'
  on-primary-fixed: '#001c37'
  on-primary-fixed-variant: '#314865'
  secondary-fixed: '#b4ebff'
  secondary-fixed-dim: '#3cd7ff'
  on-secondary-fixed: '#001f27'
  on-secondary-fixed-variant: '#004e5f'
  tertiary-fixed: '#d3e4fe'
  tertiary-fixed-dim: '#b7c8e1'
  on-tertiary-fixed: '#0b1c30'
  on-tertiary-fixed-variant: '#38485d'
  background: '#f7f9fb'
  on-background: '#191c1e'
  surface-variant: '#e0e3e5'
typography:
  display-lg:
    fontFamily: Hanken Grotesk
    fontSize: 48px
    fontWeight: '700'
    lineHeight: 56px
    letterSpacing: -0.02em
  headline-lg:
    fontFamily: Hanken Grotesk
    fontSize: 32px
    fontWeight: '600'
    lineHeight: 40px
    letterSpacing: -0.01em
  headline-lg-mobile:
    fontFamily: Hanken Grotesk
    fontSize: 28px
    fontWeight: '600'
    lineHeight: 36px
  headline-md:
    fontFamily: Hanken Grotesk
    fontSize: 24px
    fontWeight: '600'
    lineHeight: 32px
  body-lg:
    fontFamily: Inter
    fontSize: 18px
    fontWeight: '400'
    lineHeight: 28px
  body-md:
    fontFamily: Inter
    fontSize: 16px
    fontWeight: '400'
    lineHeight: 24px
  label-md:
    fontFamily: Inter
    fontSize: 14px
    fontWeight: '600'
    lineHeight: 20px
    letterSpacing: 0.02em
  label-sm:
    fontFamily: Inter
    fontSize: 12px
    fontWeight: '500'
    lineHeight: 16px
rounded:
  sm: 0.25rem
  DEFAULT: 0.5rem
  md: 0.75rem
  lg: 1rem
  xl: 1.5rem
  full: 9999px
spacing:
  base: 8px
  container-max: 1280px
  gutter: 24px
  margin-mobile: 16px
  margin-desktop: 40px
  stack-sm: 12px
  stack-md: 24px
  stack-lg: 48px
---

## Brand & Style

The design system is engineered for a high-intelligence travel platform that balances the reliability of a logistics engine with the inspiration of a luxury concierge. The brand personality is "The Intuitive Pathbreaker"—visionary, precise, and effortlessly helpful.

The visual style utilizes a **Modern Minimalist** foundation infused with **Glassmorphism**. High-density information (itineraries, flight data) is balanced by generous white space and translucent overlays that suggest depth and digital intelligence. The UI should evoke a sense of calm control, guiding the user from complex planning to seamless exploration.

## Colors

The palette is anchored by **Deep Tech Blue** (#0A2540), representing authority and professional reliability. **Vibrant Azure** (#00D4FF) is reserved strictly for interactive elements, AI-driven insights, and "thinking" states, creating a clear mental model for where the intelligence resides.

Backgrounds primarily use a crisp white (#FFFFFF) or a very light cool gray (#F8FAFC) to maintain a high-end editorial feel. Surface colors for cards and containers use subtle semi-transparent whites (Alpha 70-80%) when placed over photography to achieve the glassmorphic effect.

## Typography

This design system uses **Hanken Grotesk** for headlines to provide a sharp, contemporary edge that feels modern and engineered. **Inter** is utilized for body text and functional labels due to its exceptional legibility and systematic, utilitarian nature.

Scale is used to create a clear hierarchy. Large display sizes are reserved for inspirational destination titles, while labels use slightly increased letter spacing and semi-bold weights to remain legible even when placed on semi-transparent glass backgrounds.

## Layout & Spacing

The layout follows a **Fluid Grid** model with a maximum container width of 1280px for readability. A 12-column system is used for desktop, transitioning to 4 columns for mobile. 

Spacing is governed by an 8px linear scale. Large-scale vertical "stacks" (48px+) are used between major sections to emphasize the minimalist aesthetic. Itinerary views should use tight, structured gutters (16-24px) to keep data-heavy sections feeling cohesive and organized.

## Elevation & Depth

Hierarchy is established through **Glassmorphism** and **Ambient Shadows**. 

1.  **Base Layer:** Solid light neutral background.
2.  **Surface Layer (Cards):** White background with 0.8 opacity, a 1px solid white border at 0.2 opacity, and a background blur of 12px.
3.  **Active/Hover Layer:** A soft, diffused shadow (Blur: 20px, Y: 8, Color: Primary Blue at 0.05 opacity) to lift the element.
4.  **Floating UI (AI Prompts):** Higher blur values (24px+) and a subtle glow effect using the Secondary Azure color to signify the "AI presence."

## Shapes

The shape language is **Rounded**, using 0.5rem (8px) as the base radius. This strikes a balance between the precision of a tech platform and the approachability of a travel companion.

- **Buttons & Chips:** Use `rounded-lg` (16px) or full pill-shapes for a more modern, friendly feel.
- **Cards & Input Fields:** Standard `rounded` (8px).
- **Imagery:** Always clipped with the base roundedness to maintain consistency with the UI containers.

## Components

### Buttons
- **Primary:** Solid Deep Tech Blue with white text. High contrast, sharp edges (rounded-md).
- **Secondary/AI:** Solid Azure with Deep Blue text for high-action AI prompts.
- **Ghost:** Transparent background with 1px border; used for secondary actions on image backgrounds.

### Search & Inputs
Large, prominent input fields are the "command center." They feature 18px text and ample padding (16px 24px). When focused, the border transitions to the Azure accent with a soft glow.

### Itinerary Cards
Structured layouts with a left-hand "time-rail" or icon indicator. Use the glassmorphic style for these cards when they overlap map views or photography.

### AI Thinking State
A pulsing gradient line or a subtle "shimmer" effect across the top of a card using the Azure (#00D4FF) to Primary (#0A2540) gradient.

### Chips
Small, pill-shaped tags used for destination categories (e.g., "Adventure," "Luxury"). Use low-opacity fills of the primary color with bold label text.