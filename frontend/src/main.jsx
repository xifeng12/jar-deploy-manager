import React from 'react';
import { createRoot } from 'react-dom/client';
import App from './App.jsx';
import '@astryxdesign/theme-neutral/fonts.css';
import '@astryxdesign/core/reset.css';
import '@astryxdesign/core/astryx.css';
import '@astryxdesign/theme-neutral/theme.css';
import './styles.css';

createRoot(document.getElementById('root')).render(<App />);
