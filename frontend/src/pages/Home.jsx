import React from 'react';
import Hero from '../components/hero';
import Featured from '../components/featured';
import Earn from '../components/earn';
import Contact from '../components/Contact';
import { useDocumentTitle } from '../hooks/useDocumentTitle';

const Home = ({ onNotify }) => {
  useDocumentTitle('Penny Wise | Self-Directed Crypto IRAs & Staking');
  return (
    <>
      <Hero onNotify={onNotify} />
      <Featured />
      <Earn onNotify={onNotify} />
      <Contact onNotify={onNotify} />
    </>
  );
};

export default Home;

