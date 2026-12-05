import React from 'react';
import Hero from '../components/hero';
import Featured from '../components/featured';
import Earn from '../components/earn';
import Contact from '../components/Contact';
import { useDocumentTitle } from '../hooks/useDocumentTitle';
import { usePageMetadata } from '../hooks/usePageMetadata';

const Home = ({ onNotify }) => {
  useDocumentTitle('Penny Wise | Self-Directed Crypto IRAs & Staking');
  usePageMetadata({
    title: 'Penny Wise | Self-Directed Crypto IRAs & Staking',
    description:
      'Explore crypto IRA information, browse cryptocurrency market prices, estimate illustrative APY returns, and contact Penny Wise.',
    path: '/',
  });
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

