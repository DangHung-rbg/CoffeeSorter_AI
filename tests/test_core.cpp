#include <cassert>
#include <cstring>
#include <iostream>
#include "../firmware/CoffeeSorter_ESP32/sorter_core.h"
bool levels[8];int pulses[8];const char* why=nullptr;
void output(uint8_t i,bool on){levels[i]=on;if(on)++pulses[i];}
void fault(const char* s){why=s;}
SorterCore make(){for(int i=0;i<8;++i){levels[i]=false;pulses[i]=0;}why=nullptr;SorterCore s;s.output=output;s.fault=fault;s.arm();return s;}
int main(){
 auto s=make();
 // Mọi làn: U tách tại khối1; D tách khối2; R đi qua; X vào khối2.
 uint32_t seq=1,tm=0;
 for(uint8_t lane=1;lane<=4;++lane){
  for(char r:{'U','D','R','X'}){
   assert(s.accept(seq,lane,r,tm));assert(s.accept(seq,lane,r,tm));
   assert(s.first[lane-1].count==1);s.sensor(lane-1,tm+10);
   if(r!='U')s.sensor(lane+3,tm+20);
   s.tick(tm+120);s.tick(tm+200);s.tick(tm+501);assert(s.armed);
   ++seq;tm+=600;
  }
  assert(pulses[lane-1]==1);assert(pulses[lane+3]==2);
 }
 for(bool on:levels)assert(!on);
 s=make();assert(s.accept(1,1,'U',0));s.sensor(0,10);s.tick(109);assert(!levels[0]);s.tick(110);assert(levels[0]);s.tick(190);assert(!levels[0]);
 s.stop();for(bool on:levels)assert(!on);assert(!s.first[0].count&&!s.channels[0].shots.count);
 s=make();s.sensor(4,0);assert(!s.armed&&strcmp(why,"UNMATCHED_SENSOR2")==0);
 s=make();assert(s.accept(1,1,'U',0));s.sensor(0,0);assert(s.accept(2,1,'U',0));s.sensor(0,0);s.tick(100);s.tick(101);assert(!s.armed&&strcmp(why,"PULSE_OVERLAP")==0);
 s=make();assert(s.accept(1,1,'D',0));s.tick(FIRST_MAX_AGE_MS);assert(!s.armed&&strcmp(why,"STALE_QUEUE")==0);
 s=make();uint32_t start=0xfffffff0U;assert(s.accept(1,1,'U',start));s.sensor(0,start);s.tick(start+100U);assert(levels[0]);s.tick(start+180U);assert(!levels[0]);
 s=make();for(uint32_t i=1;i<=32;++i)assert(s.accept(i,1,'R',0));assert(!s.accept(33,1,'R',0));assert(!s.armed);
 std::cout<<"PASS: 4 lanes U/D/R/X, duplicate ACK, timings, cutoff, stop, mismatch, overlap, stale queue, rollover, overflow\n";
}
