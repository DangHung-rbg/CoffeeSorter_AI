#pragma once
#include <cstdint>
#include <string>
#include <deque>
using std::uint8_t;using std::uint32_t;
constexpr uint8_t LOW=0,HIGH=1,INPUT=0,OUTPUT=1;
inline uint32_t mockMillis=0;inline uint8_t pins[64]{};
inline uint32_t millis(){return mockMillis;}
inline void pinMode(uint8_t,uint8_t){}
inline void digitalWrite(uint8_t p,uint8_t v){pins[p]=v;}
inline int digitalRead(uint8_t p){return pins[p];}
struct MockSerial{
 std::deque<char> rx;std::string tx;
 void begin(int){}
 int available(){return int(rx.size());}
 int read(){int c=rx.front();rx.pop_front();return c;}
 int availableForWrite(){return 64;}
 size_t write(const uint8_t* b,size_t n){tx.append(reinterpret_cast<const char*>(b),n);return n;}
 void feed(const std::string& s){for(char c:s)rx.push_back(c);}
};
inline MockSerial Serial;
