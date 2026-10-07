#include <Arduino.h>
#include <stdio.h>
#include <string.h>
#include "sorter_core.h"
// ESP32 classic/WROOM, KHÔNG dùng mapping này cho S3/WROVER có PSRAM trên 16/17.
// OUT cảm biến dùng pull-up NGOÀI 10k lên 3.3V; GPIO34/35/36/39 không có pull-up nội.
// MOSFET active HIGH, mỗi S/IN có pull-down 10k; POWER riêng đúng điện áp cuộn.
// Diode song song mỗi cuộn: đầu vạch tới cuộn +. GND chung theo sơ đồ đã gửi.
const uint8_t SENSOR[8]={27,32,33,25,34,35,36,39};
const uint8_t MOSFET[8]={26,18,19,23,21,22,16,17};
const uint8_t SENSOR_ACTIVE=LOW, MOSFET_ON=HIGH, MOSFET_OFF=LOW;
const uint32_t HEARTBEAT_MS=1200;
SorterCore sorter;uint32_t sessionToken=0,lastHost=0,bootTime=0;
struct SensorState {bool candidate=false,stable=false;uint32_t since=0;};
SensorState sensors[8];
char tx[32][96];uint8_t txHead=0,txCount=0,txPos=0;bool txOverflow=false;
char rx[128];uint8_t rxLen=0;
void queueLine(const char* s){
  if(txCount==32){txOverflow=true;return;}
  snprintf(tx[(txHead+txCount)%32],96,"%s\n",s);++txCount;
}
void drainTx(){
  if(!txCount)return;
  size_t remaining=strlen(tx[txHead])-txPos;
  int available=Serial.availableForWrite();if(available<=0)return;
  size_t n=remaining;if(n>size_t(available))n=size_t(available);if(n>64)n=64;
  txPos+=Serial.write(reinterpret_cast<const uint8_t*>(tx[txHead]+txPos),n);
  if(txPos==strlen(tx[txHead])){txHead=(txHead+1)%32;--txCount;txPos=0;}
}
void setOutput(uint8_t i,bool on){digitalWrite(MOSFET[i],on?MOSFET_ON:MOSFET_OFF);}
void reportEvent(uint32_t seq,uint8_t stage,const char* action){
  char b[96];snprintf(b,sizeof b,"<EVENT:%lu:%lu:%u:%s>",(unsigned long)sessionToken,(unsigned long)seq,stage,action);queueLine(b);
}
void reportFault(const char* reason){char b[96];snprintf(b,sizeof b,"<FAULT:%s>",reason);queueLine(b);}
void processCommand(const char* s,uint32_t now){
  if(strcmp(s,"<PING>")==0){lastHost=now;queueLine("<PONG>");return;}
  if(strcmp(s,"<HELLO:2>")==0){queueLine("<READY:COFFEE2>");return;}
  if(strcmp(s,"<ESTOP>")==0){sorter.stop();queueLine("<ESTOP_ACK>");return;}
  unsigned long a=0,b=0,c=0,d=0;char route=0;int end=0;char reply[96];
  if(sscanf(s,"<CFG:%lu:%lu:%lu:%lu>%n",&a,&b,&c,&d,&end)==4&&end==int(strlen(s))){
    if(sorter.armed||a<1||a>8||b>30000||c<1||c>3000||d>30000){sorter.trip("BAD_CONFIG");return;}
    sorter.timing[a-1].wait=uint32_t(b);sorter.timing[a-1].pulse=uint32_t(c);sorter.timing[a-1].rest=uint32_t(d);
    snprintf(reply,sizeof reply,"<ACK_CFG:%lu>",a);queueLine(reply);return;
  }
  end=0;
  if(sscanf(s,"<ARM:%lu>%n",&a,&end)==1&&end==int(strlen(s))&&a&&a<=UINT32_MAX){
    if(sorter.armed){
      if(a!=sessionToken){sorter.trip("SESSION_CONFLICT");return;}
    }else{
      bool clear=SorterCore::elapsed(now,bootTime,1000);
      for(uint8_t i=0;i<8;++i)if(sensors[i].stable||sensors[i].candidate)clear=false;
      if(!clear){queueLine("<NACK:NOT_CLEAR>");return;}
      sessionToken=uint32_t(a);sorter.arm();
    }
    lastHost=now;snprintf(reply,sizeof reply,"<ARMED:%lu>",a);queueLine(reply);return;
  }
  end=0;
  if(sscanf(s,"<ITEM:%lu:%lu:%lu:%c>%n",&a,&b,&c,&route,&end)==4&&end==int(strlen(s))){
    if(!sorter.armed||a!=sessionToken||b>UINT32_MAX||c<1||c>4||!sorter.accept(uint32_t(b),uint8_t(c),route,now)){
      sorter.trip("ITEM_REJECTED");return;
    }
    lastHost=now;snprintf(reply,sizeof reply,"<ACK_ITEM:%lu:%lu>",a,b);queueLine(reply);return;
  }
  sorter.trip("BAD_COMMAND");
}
void setup(){
  for(uint8_t i=0;i<8;++i){digitalWrite(MOSFET[i],MOSFET_OFF);pinMode(MOSFET[i],OUTPUT);digitalWrite(MOSFET[i],MOSFET_OFF);pinMode(SENSOR[i],INPUT);}
  Serial.begin(115200);bootTime=millis();lastHost=bootTime;
  sorter.output=setOutput;sorter.event=reportEvent;sorter.fault=reportFault;sorter.stop();
  for(uint8_t i=0;i<8;++i){sensors[i].candidate=sensors[i].stable=digitalRead(SENSOR[i])==SENSOR_ACTIVE;sensors[i].since=bootTime;}
  queueLine("<READY:COFFEE2>");
}
void loop(){
  uint32_t now=millis();sorter.tick(now);
  if(sorter.armed&&SorterCore::elapsed(now,lastHost,HEARTBEAT_MS))sorter.trip("HEARTBEAT_LOST");
  // Debounce không chặn loop: một cạnh phát hiện = một hạt.
  for(uint8_t i=0;i<8;++i){
    auto& s=sensors[i];bool active=digitalRead(SENSOR[i])==SENSOR_ACTIVE;
    if(active!=s.candidate){s.candidate=active;s.since=now;}
    if(s.candidate!=s.stable&&SorterCore::elapsed(now,s.since,s.candidate?3:30)){
      s.stable=s.candidate;if(s.stable)sorter.sensor(i,now);
    }
  }
  uint8_t budget=128;
  while(budget--&&Serial.available()){
    char c=char(Serial.read());if(c=='\r')continue;
    if(c=='\n'){rx[rxLen]=0;if(rxLen)processCommand(rx,millis());rxLen=0;}
    else if(rxLen<sizeof(rx)-1)rx[rxLen++]=c;
    else{rxLen=0;sorter.trip("RX_OVERFLOW");}
  }
  if(txOverflow){txHead=txCount=txPos=0;txOverflow=false;sorter.trip("TX_OVERFLOW");}
  drainTx();
}
