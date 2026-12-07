/** @type {import('tailwindcss').Config} */
// Antes esta configuración vivía en un <script> dentro de cada plantilla
// (Tailwind por CDN). Ahora se compila a app/static/css/tailwind.css.
module.exports = {
  content: [
    './app/**/templates/**/*.html',
    './app/**/*.py',
    './app/static/**/*.js',
    '!./app/staticfiles/**',
    '!./app/**/migrations/**',
  ],
  theme: {
    extend: {
      fontFamily: {
        sans: ['Inter', 'system-ui', '-apple-system', 'Segoe UI', 'sans-serif'],
        brand: ['"Playfair Display"', 'Georgia', 'serif'],
      },
      colors: {
        // Paleta corporativa Rojoz
        rojoz: {
          50: '#fef2f2',
          100: '#fee2e2',
          200: '#fecaca',
          300: '#fca5a5',
          400: '#f87171',
          500: '#C4574E', // Rojo quemado principal
          600: '#A0372A', // Rojo corporativo
          700: '#7A2518', // Rojo oscuro
          800: '#5a1a0f',
          900: '#3d100a',
        },
        ink: '#1f2937',
        mist: '#f9fafb',
        charcoal: '#2b2d31',
        warm: '#fef7f5',
      },
      backgroundImage: {
        'soft-wash': 'linear-gradient(135deg, #fef7f5 0%, #ffffff 35%, #f9fafb 100%)',
        'brand-gradient': 'linear-gradient(135deg, #A0372A 0%, #C4574E 100%)',
        'brand-subtle': 'linear-gradient(135deg, rgba(160,55,42,0.03) 0%, rgba(196,87,78,0.06) 100%)',
      },
    },
  },
  plugins: [],
};
