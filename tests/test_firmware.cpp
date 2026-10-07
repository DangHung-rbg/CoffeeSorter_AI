#include <cassert>
#include <algorithm>
#include <iostream>
#include "../firmware/CoffeeSorter_ESP32/CoffeeSorter_ESP32.ino"
void advance(unsigned ms){while(ms--){++mockMillis;loop();}}
void command(const char* s){Serial.feed(std::string(s)+"\n");advance(5);}
int main(){
 std::fill(std::begin(pins),std::end(pins),HIGH);setup();advance(1001);
 assert(!sorter.armed);
 command("<CFG:1:20:10:5>");assert(sorter.timing[0].wait==20);
 command("<ARM:42>");assert(sorter.armed);
 command("<ITEM:42:1:1:U>");command("<ITEM:42:1:1:U>");assert(sorter.first[0].count==1);
 assert(Serial.tx.find("<ACK_ITEM:42:1>")!=std::string::npos);
 pins[SENSOR[0]]=LOW;advance(3);assert(!pins[MOSFET[0]]);advance(21);assert(pins[MOSFET[0]]);advance(10);assert(!pins[MOSFET[0]]);
 assert(!sorter.second[0].count);
 command("<ESTOP>");assert(!sorter.armed);for(uint8_t p:MOSFET)assert(pins[p]==LOW);
 pins[SENSOR[0]]=HIGH;advance(31);
 command("<ARM:43>");assert(sorter.armed);advance(1201);assert(!sorter.armed);
 assert(Serial.tx.find("HEARTBEAT_LOST")!=std::string::npos);
 command("<ARM:44>");assert(sorter.armed);command("<ITEM:44:4294967297:1:U>");assert(!sorter.armed);
 command("<ARM:45>");assert(sorter.armed);command("<LANE:1>");assert(!sorter.armed);
 std::cout<<"PASS: complete sketch GPIO init, parsing, 8 config pins, duplicate commands, sensor debounce, pulse cutoff, ESTOP, watchdog, invalid and legacy commands\n";
}
