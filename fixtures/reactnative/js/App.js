import React, {useState} from 'react';
import {
  Pressable,
  SafeAreaView,
  ScrollView,
  StatusBar,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';

function Item({index}) {
  const [liked, setLiked] = useState(false);
  return (
    <Pressable testID={`card-${index}`} style={{padding: 8}}>
      <View style={{flexDirection: 'row'}}>
        <View accessible accessibilityLabel={`Picture ${index}`} style={{width: 48, height: 48, backgroundColor: '#888'}} />
        <View>
          <Text>Product {index}</Text>
          <Text>Short description of product {index}</Text>
          <Text>$ {index}.90</Text>
        </View>
      </View>
      <View style={{flexDirection: 'row'}}>
        <Pressable testID={`like-${index}`} onPress={() => setLiked(!liked)}>
          <Text>{liked ? 'Unlike' : 'Like'} {index}</Text>
        </Pressable>
        <Pressable testID={`share-${index}`} onPress={() => {}}>
          <Text>Share {index}</Text>
        </Pressable>
      </View>
    </Pressable>
  );
}

export default function App({cards}) {
  return cards ? (
    <ScrollView style={{marginTop: StatusBar.currentHeight ?? 0}}>
      {Array.from({length: cards}, (_, i) => <Item key={i} index={i} />)}
    </ScrollView>
  ) : <Counter />;
}

function Counter() {
  const [count, setCount] = useState(0);
  const [value, setValue] = useState('');

  return (
    <SafeAreaView style={styles.screen}>
      <View style={styles.content}>
        <Pressable
          accessible
          accessibilityRole="button"
          accessibilityLabel={`React Native count: ${count}`}
          testID="rn-button"
          onPress={() => setCount(current => current + 1)}
          style={styles.button}>
          <Text style={styles.buttonText}>React Native count: {count}</Text>
        </Pressable>
        <TextInput
          accessibilityLabel="React Native input"
          testID="rn-input"
          value={value}
          onChangeText={setValue}
          placeholder="Unicode: café / 東京 / مرحباً"
          placeholderTextColor="#667085"
          style={styles.input}
        />
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
    // Android 15 draws behind the status bar. Keep the entire press target
    // inside the app, including on displays with a cutout.
    paddingTop: StatusBar.currentHeight ?? 0,
    backgroundColor: '#f7f8fc',
  },
  content: {
    flex: 1,
    alignItems: 'flex-start',
    padding: 24,
    gap: 20,
  },
  button: {
    minHeight: 52,
    justifyContent: 'center',
    borderRadius: 12,
    backgroundColor: '#315bd6',
    paddingHorizontal: 18,
  },
  buttonText: {
    color: 'white',
    fontSize: 17,
    fontWeight: '600',
  },
  input: {
    minWidth: 280,
    minHeight: 52,
    borderColor: '#98a2b3',
    borderWidth: 1,
    borderRadius: 8,
    paddingHorizontal: 12,
    color: '#101828',
  },
});
